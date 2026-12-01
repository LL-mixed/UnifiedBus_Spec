"""SVG emission for figvec figures: the same decomposition and text calibration as the TikZ pipeline
(tikzbuild.py), written as an SVG with real text, rendered by headless Google Chrome, aligned to the
source bitmap and checked with the same measurements.

The SVG master is figures/svg/<chapter>/<name>.svg; the PDF placed in the document
(figures/svgpdf/<chapter>/<name>.pdf) is printed from it by Chrome (make_pdf).  Coordinates in the SVG are
source-bitmap pixels (origin top-left, y down); its width/height in CSS pt make one pixel fig.unit TeX pt,
i.e. it has exactly the natural size of the TikZ version.

    svgbuild.py [-q] png...                        one figure end to end (prints the report / one result line)
    svgbuild.py --from-tikz <repo> <ch>/<name>...   an installed TikZ figure -> SVG, keeping its calibrated
                                                   text, fonts and positions (the source PNG comes from git)
    svgbuild.py --install <repo> <ch>/<name>...    install verified figures from the work directories
    svgbuild.py --pdf <svg>...                     print the PDF of an SVG next to it
"""
from types import SimpleNamespace
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import cv2
import unicodedata
import numpy as np
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tikzbuild as T       # noqa: E402
F = T.F

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
WORK = "/tmp/svgpilot/swork"
PROFILE = "/tmp/svgpilot/chrome-profile-"
CJK_FALLBACK = ["Heiti SC", "PingFang HK", "PingFang SC"]    # the document's sans CJK font (ctex, macOS font set; the
                                                           # PingFang files carry an embedding restriction: Chrome
                                                           # prints them as Type3 procedures, Heiti as TrueType)
FONT_FILES = "/tmp/svgpilot/fontfiles.json"
LM_DIR = os.path.expanduser("~/texlive/texmf-dist/fonts/opentype/public/lm")
CJK_SERIF = ["Songti SC", "STSong"]               # ... and its serif CJK fonts
DSF = "1"                      # headless Chrome: one CSS px per unit at device scale 1


# ------------------------------------------------------------------ rendering
def chrome(args, timeout=120):
    """headless Chrome; one profile directory per process so that parallel runs do not disturb each other"""
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--user-data-dir=" + PROFILE + str(os.getpid()), "--hide-scrollbars"] + args
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout).returncode


def _wrapper(svg, w_css, h_css, extra="", box=None):
    """an HTML page holding the SVG *inline* (an <img> reference would be resampled by Chrome and shift the
    far edge of a figure by up to 1 px): <html><head><style>…</style></head><body><svg …/></body></html>.
    `box` = (width, height) in whole CSS px: the SVG is laid out in a box of that size with its viewBox enlarged
    by the same ratios (the drawing keeps its scale and sits at the top left)."""
    d, name = os.path.split(svg)
    vd = os.path.join(WORK, "_views")                     # never next to the SVG: that may be the repository
    os.makedirs(vd, exist_ok=True)
    html = os.path.join(vd, hashlib.md5(os.path.abspath(d).encode()).hexdigest()[:8] + "_" + name[:-4] + "_view.html")
    txt = re.sub(r'^<\?xml[^>]*>\s*', "", open(svg, encoding="utf-8").read())
    if box:
        txt = _enlarged(txt, box)
    open(html, "w", encoding="utf-8").write(
        '<!doctype html><html><head><meta charset="utf-8"><style>%shtml,body{margin:0;padding:0;background:#fff}'
        'body>svg{display:block;width:%s;height:%s;-webkit-print-color-adjust:exact;print-color-adjust:exact}'
        '</style></head><body>%s</body></html>' % (extra, w_css, h_css, txt))
    return html


def _natural(txt):
    """the natural size of an SVG (in CSS pt) as its root element declares it"""
    m = re.search(r'width="([0-9.]+)pt" height="([0-9.]+)pt"', txt)
    return float(m.group(1)), float(m.group(2))


def _enlarged(txt, box):
    """the SVG text with its viewBox enlarged so that it fills a box of `box` = (w, h) whole CSS px at the
    scale of its natural size.  Chrome clips an SVG to a box of whole CSS px, whatever fraction its CSS size
    has: laid out at 306.23 pt it dropped everything below 306 pt -- the last row of a figure 1466 px tall
    (up to a pixel of 4.8 source px for a figure printed at its natural size), and the last column likewise."""
    wpt, hpt = _natural(txt)
    bw, bh = float(box[0]) * 0.75, float(box[1]) * 0.75                 # CSS px -> pt
    m = re.search(r'viewBox="([\-\d.]+) ([\-\d.]+) ([\d.]+) ([\d.]+)"', txt)
    if m is None or bw < wpt - 1e-6 or bh < hpt - 1e-6:
        return txt
    x, y, w, h = (float(v) for v in m.groups())
    return txt[:m.start()] + 'viewBox="%s %s %.6f %.6f"' % (m.group(1), m.group(2), w * bw / wpt, h * bh / hpt) + txt[m.end():]


def render_screen(svg, W, H):
    """the SVG drawn by a headless Chrome window (1 CSS px per source pixel): an RGB array of W x H"""
    html = _wrapper(svg, "%dpx" % W, "%dpx" % H)
    shot = os.path.join(os.path.dirname(svg), "_shot%d.png" % os.getpid())
    if os.path.exists(shot):
        os.remove(shot)
    chrome(["--window-size=%d,%d" % (W, H), "--force-device-scale-factor=" + DSF, "--screenshot=" + shot, "file://" + html])
    pm = cv2.imread(shot)
    if pm is None:
        raise RuntimeError("Chrome did not render %s" % svg)
    os.remove(shot)
    return cv2.cvtColor(pm, cv2.COLOR_BGR2RGB)[:H, :W]


def render_svg(svg, W, H, out_png=None):
    """the SVG as it goes into the document: printed to PDF by Chrome (next to the SVG, <name>.pdf) and
    rasterised at source resolution (1 source pixel = 1 px): an RGB array of W x H."""
    d = pymupdf.open(make_pdf(svg, svg[:-4] + ".pdf"))
    z = W / d[0].rect.width
    pix = d[0].get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
    ren = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    d.close()
    if ren.shape[0] < H or ren.shape[1] < W:
        raise RuntimeError("render of %s is %dx%d, expected %dx%d" % (svg, ren.shape[1], ren.shape[0], W, H))
    ren = np.ascontiguousarray(ren[:H, :W])
    if out_png:
        pymupdf.Pixmap(pymupdf.csRGB, ren.shape[1], ren.shape[0], ren.tobytes(), False).save(out_png)
    return ren


def make_pdf(svg, out_pdf=None):
    """print the SVG to a one-page PDF of exactly its natural size (width x height in CSS pt = bp), real
    text.  Chrome quantises the page size of a print (up to 0.4 bp off), so the page is made 2 pt larger
    than the figure and then cropped to the figure: the PDF a document includes is figures/svgpdf/...,
    regenerated from the SVG with `svgbuild.py --pdf <svg>`."""
    txt = open(svg, encoding="utf-8").read()
    m = re.search(r'width="([0-9.]+)pt" height="([0-9.]+)pt"', txt)
    wpt, hpt = float(m.group(1)), float(m.group(2))
    pw, ph = math.ceil(wpt) + 2, math.ceil(hpt) + 2
    box = (math.ceil(wpt * 4.0 / 3.0 + 1e-6), math.ceil(hpt * 4.0 / 3.0 + 1e-6))   # whole CSS px, never smaller
    html = _wrapper(svg, "%dpx" % box[0], "%dpx" % box[1], "@page{size:%dpt %dpt;margin:0;}" % (pw, ph), box=box)
    out_pdf = out_pdf or svg[:-4] + ".pdf"
    tmp = out_pdf + ".tmp.pdf"
    for f in (tmp,):
        if os.path.exists(f):
            os.remove(f)
    chrome(["--no-pdf-header-footer", "--print-to-pdf=" + tmp, "file://" + html])
    if not os.path.exists(tmp) or os.path.getsize(tmp) < 500:
        raise RuntimeError("Chrome did not print %s" % svg)
    d = pymupdf.open(tmp)
    r = d[0].rect
    n = len(d)
    if n != 1 or r.width < wpt - 0.01 or r.height < hpt - 0.01 or r.width > pw + 0.12 or r.height > ph + 0.12:
        d.close()
        raise RuntimeError("printed %s is %d page(s) of %.3f x %.3f bp, expected one of at least %.3f x %.3f"
                           % (svg, n, r.width, r.height, wpt, hpt))
    # media box = crop box = the figure, anchored at the origin: the printed page is taller than the figure by
    # a couple of points (Chrome quantises the page size) and the figure sits at its TOP, so the content is moved
    # down onto the origin and the page is then cut to the figure.  A form whose media box has an origin other
    # than (0, 0) -- or differs from its crop box -- is placed by xdvipdfmx a fraction of a point off its TeX box.
    ph = d[0].rect.height
    parts = [d.xref_stream(x) for x in d[0].get_contents()]
    d.update_stream(d[0].get_contents()[0], ("q 1 0 0 1 0 %.6f cm\n" % (hpt - ph)).encode()
                    + b"\n".join(parts) + b"\nQ")
    d[0].set_contents(d[0].get_contents()[0])
    d[0].set_mediabox(pymupdf.Rect(0, 0, wpt, hpt))
    d.save(tmp + "2", garbage=3, deflate=True)
    d.close()
    os.remove(tmp)
    os.replace(tmp + "2", out_pdf)
    return out_pdf


# ------------------------------------------------------------------ emission
def _esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _hex(c):
    return "#%02X%02X%02X" % tuple(int(round(v)) for v in list(c)[:3])


def _fmt(v):
    return ("%.2f" % v).rstrip("0").rstrip(".") if abs(v - round(v)) > 0.004 else "%d" % round(v)


def _font_files():
    """{family or full name: {subfamily: [file, index in the collection]}}: the installed fonts (the system
    font folders and the on-demand font assets of macOS) plus the TeX Live Latin Modern faces."""
    if os.path.exists(FONT_FILES):
        return json.load(open(FONT_FILES))
    import glob
    from fontTools.ttLib import TTFont, TTCollection
    out = {}
    lm = [("Latin Modern Sans", "Regular", "lmsans10-regular.otf"), ("Latin Modern Sans", "Bold", "lmsans10-bold.otf"),
          ("Latin Modern Roman", "Regular", "lmroman10-regular.otf"), ("Latin Modern Roman", "Bold", "lmroman10-bold.otf"),
          ("Latin Modern Mono", "Regular", "lmmono10-regular.otf")]
    found = [(os.path.join(LM_DIR, f), 0, fa, su) for fa, su, f in lm if os.path.exists(os.path.join(LM_DIR, f))]
    dirs = list(T.FONT_DIRS) + sorted(glob.glob("/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*.asset/AssetData"))
    for d in dirs:
        files = []
        for pat in ("*.ttf", "*.otf", "*.ttc", "*.TTF", "*.OTF", "*.TTC"):
            files += glob.glob(os.path.join(d, "**", pat), recursive=True)
        for fn in files:
            try:
                fonts = TTCollection(fn).fonts if fn.lower().endswith(".ttc") else [TTFont(fn, lazy=True)]
            except Exception:
                continue
            for k, f in enumerate(fonts):
                try:
                    nm = f["name"]
                    fam, sub, full = nm.getDebugName(1) or "", nm.getDebugName(2) or "", nm.getDebugName(4) or ""
                    fam16, sub17 = nm.getDebugName(16), nm.getDebugName(17)
                except Exception:
                    continue
                for key, sk in {q for q in ((fam, sub), (full, sub), (fam16, sub17)) if q[0] and q[1]}:   # legacy names pair with
                    out.setdefault(key, {}).setdefault(sk, [fn, k])                                   # legacy names, as in CoreText
    for fn, k, fa, su in found:
        out.setdefault(fa, {}).setdefault(su, [fn, k])
    json.dump(out, open(FONT_FILES, "w"), ensure_ascii=False)
    return out


_FACES = {}


def _face(path, k):
    """(glyph set, cmap, upem) of a font face"""
    if (path, k) not in _FACES:
        from fontTools.ttLib import TTFont, TTCollection
        f = TTCollection(path).fonts[k] if path.lower().endswith(".ttc") else TTFont(path, lazy=True)
        _FACES[(path, k)] = (f.getGlyphSet(), f.getBestCmap() or {}, f["head"].unitsPerEm, {})   # the last: bounds per glyph
    return _FACES[(path, k)]


def _node_faces(n):
    """[(glyph set, cmap, upem)] in the order Chrome tries them for the node's stack and weight"""
    out, seen = [], set()
    ff = _font_files()
    for name in font_stack(n):
        faces = ff.get(name) or {}
        want = "Bold" if n["bold"] else "Regular"
        face = faces.get(want) or faces.get("Demi Bold" if n["bold"] else "Medium") or (next(iter(faces.values())) if faces else None)
        if face and tuple(face) not in seen:
            seen.add(tuple(face))
            out.append(_face(*face))
    return out


def _bounds(face, gname):
    """(xMin, yMin, xMax, yMax) of a glyph in font units; cached per face (glyph names repeat across fonts)"""
    gs, cmap, upem, cache = face
    if gname not in cache:
        from fontTools.pens.boundsPen import BoundsPen
        pen = BoundsPen(gs)
        try:
            gs[gname].draw(pen)
        except Exception:
            pen.bounds = None
        cache[gname] = pen.bounds
    return cache[gname]


def ink_extents(text, faces):
    """(ascent, descent) of a string in em units, from the glyph outlines of the fonts that draw it:
    the largest rise above and drop below the baseline over its characters (space and blanks count
    for nothing), as XeTeX measures the box of a node with anchor=center"""
    A = D = 0.0
    for ch in text:
        if ch.isspace():
            continue
        for face in faces:
            gs, cmap, upem, _ = face
            g = cmap.get(ord(ch))
            if g is None:
                continue
            b = _bounds(face, g)
            if b:
                A, D = max(A, b[3] / upem), max(D, -b[1] / upem)
            break
    return A, D


def text_width(n):
    """advance width of a node's text in em units (the fonts that draw it, as Chrome lays it out)"""
    faces = _node_faces(n)
    w = 0.0
    for ch in n["text"]:
        for face in faces:
            gs, cmap, upem, _ = face
            g = cmap.get(ord(ch))
            if g is None:
                continue
            w += gs[g].width / float(upem)
            break
        else:
            w += 0.5                                   # no font has it: a default-width box
    return w


def baseline(n, unit):
    """y of the text baseline (SVG, y down) that puts the ink centre of a node at its centre (x, y):
    y + (A - D) / 2 with the ink ascent A and descent D in pixels"""
    faces = _node_faces(n)
    A, D = ink_extents(n["text"], faces) if faces else (0.0, 0.0)
    if not faces:
        A, D = 0.72, 0.22                       # an unknown font: a typical sans-serif box
    size = n["size"] / unit
    return n["y"] + (A - D) * size / 2.0


def font_stack(n):
    """font families tried in order: 'family' if given (list), else the calibrated system family
    (nodes of T.calibrate_text carry only its index); then the CJK fonts of the document, the generic one."""
    stack = list(n["family"]) if n.get("family") else None
    if stack is None:
        fam = None
        if isinstance(n.get("fam"), int):
            fams = T.system_font_families()
            fam = fams[n["fam"]][0] if n["fam"] < len(fams) else None
        stack = ([fam] if fam else ["Latin Modern Sans"]) + CJK_FALLBACK + ["sans-serif"]
    return [re.sub(r"^'?(.*?)'?$", r"\1", f) for f in stack]


def css_family(n):
    """CSS font-family list of a node"""
    return ", ".join("'%s'" % f if " " in f else f for f in font_stack(n))


def node_colour(fig, n):
    c = n["col"]
    if isinstance(c, str):
        if getattr(fig, "svgcols", None) and c in fig.svgcols:
            return fig.svgcols[c]
        m = re.match(r"fc(\d+)$", c)
        if m:
            i = int(m.group(1))
            if i < len(fig.cen):
                return _hex(fig.cen[i])
            rgb = n.get("colrgb")                      # the palette was traced afresh; the colour itself stands
            return _hex(rgb if rgb else fig.cen[-1])
        m = re.match(r"ft(\d+)$", c)
        if m:
            return _hex(fig.extra_cols[int(m.group(1))]["rgb"])
    return _hex(c)


def _bezier(pts, tension=0.7):
    """smooth curve through the points (Catmull-Rom style, as TikZ's 'smooth, tension=0.7')"""
    n = len(pts)
    segs = ["M %s %s" % pts[0]]
    for i in range(n - 1):
        p0 = pts[i - 1] if i > 0 else pts[i]
        p3 = pts[i + 2] if i + 2 < n else pts[i + 1]
        (x1, y1), (x2, y2) = pts[i], pts[i + 1]
        c1 = (x1 + (x2 - p0[0]) * tension / 3.0, y1 + (y2 - p0[1]) * tension / 3.0)
        c2 = (x2 - (p3[0] - x1) * tension / 3.0, y2 - (p3[1] - y1) * tension / 3.0)
        segs.append("C %s %s %s %s %s %s" % (c1 + c2 + (x2, y2)))
    return " ".join(segs)


def _pts(pts):
    return " ".join("%s,%s" % (_fmt(x), _fmt(y)) for x, y in pts)


def _stroke(col, w):
    """a line of a bitmap is at least one pixel wide: a thinner stroke is spread over two pixel rows by the
    renderer and comes out paler than the source (a light grey rule read as missing ink)"""
    return 'stroke="%s" stroke-width="%s"' % (col, _fmt(max(w, MIN_STROKE)))


MIN_STROKE = 1.0


def _poly_pts(pts):
    return " ".join("%s %s" % (_fmt(x), _fmt(y)) for x, y in pts)


def body_from_fig(fig):
    """SVG elements of the primitives of a decomposed figure"""
    L = []
    for p in fig.prims:
        k = p.get("t") or p.get("kind")
        col = _hex(fig.cen[p["col"]])
        if k == "stroke":
            a, b = (p["a"], p["b"]) if p["horiz"] else (p["c"], p["c"])
            y0, y1 = (p["c"], p["c"]) if p["horiz"] else (p["a"], p["b"])
            L.append('<line x1="%s" y1="%s" x2="%s" y2="%s" %s/>' % (_fmt(a), _fmt(y0), _fmt(b), _fmt(y1), _stroke(col, p["w"])))
        elif k == "dash":
            q0, q1 = ((p["a"], p["c"]), (p["b"], p["c"])) if p["horiz"] else ((p["c"], p["a"]), (p["c"], p["b"]))
            L.append('<line x1="%s" y1="%s" x2="%s" y2="%s" %s stroke-dasharray="%s %s"/>' % (
                _fmt(q0[0]), _fmt(q0[1]), _fmt(q1[0]), _fmt(q1[1]), _stroke(col, p["w"]), _fmt(p["on"]), _fmt(p["off"])))
        elif k == "line":
            pts = p["pts"]
            if len(pts) >= 5 and p.get("smooth"):
                L.append('<path d="%s%s" fill="none" %s stroke-linejoin="round"/>' % (_bezier(pts), " Z" if p["closed"] else "", _stroke(col, p["w"])))
            elif p["closed"]:
                L.append('<polygon points="%s" fill="none" %s stroke-linejoin="round"/>' % (_pts(pts), _stroke(col, p["w"])))
            else:
                L.append('<polyline points="%s" fill="none" %s stroke-linejoin="round"/>' % (_pts(pts), _stroke(col, p["w"])))
        elif k in ("rect", "rrect"):
            x0, y0, x1, y1 = p["rect"]
            r = ' rx="%s" ry="%s"' % (_fmt(p["r"]), _fmt(p["r"])) if k == "rrect" else ""
            L.append('<rect x="%s" y="%s" width="%s" height="%s"%s fill="%s"/>' % (_fmt(x0), _fmt(y0), _fmt(x1 - x0), _fmt(y1 - y0), r, col))
        elif k == "ellipse":
            cx, cy = p["c"]
            L.append('<ellipse cx="%s" cy="%s" rx="%s" ry="%s" fill="%s"/>' % (_fmt(cx), _fmt(cy), _fmt(p["rx"]), _fmt(p["ry"]), col))
        elif k == "poly":
            L.append('<polygon points="%s" fill="%s"/>' % (_pts(p["pts"]), col))
        elif k == "restring":
            x0, y0, x1, y1 = p["rect"]
            L.append('<rect x="%s" y="%s" width="%s" height="%s" fill="none" %s/>' % (_fmt(x0), _fmt(y0), _fmt(x1 - x0), _fmt(y1 - y0), _stroke(col, p["width"])))
        elif k == "fill":
            rings = [p["outer"]] + list(p["holes"])
            # "M x y L x y ... Z" per ring (a ring is a point list, not a string: joining the formatted
            # string would put the L between its characters)
            d = " ".join("M " + " L ".join("%s %s" % (_fmt(x), _fmt(y)) for x, y in r) + " Z" for r in rings)
            L.append('<path d="%s" fill="%s" fill-rule="evenodd"/>' % (d, col))
        elif k == "head":
            L.append('<polygon points="%s" fill="%s"/>' % (_pts((p["tip"], p["p1"], p["p2"])), col))
        elif k == "dot":
            cx, cy = p["c"]
            L.append('<circle cx="%s" cy="%s" r="%s" fill="%s"/>' % (_fmt(cx), _fmt(cy), _fmt(p["r"]), col))
        else:
            raise ValueError("unknown primitive %r" % (k,))
    # glyphs traced as outlines whose strokes are fainter than the original's (the anti-aliased edge of a
    # bitmap stroke is not geometry): the shapes inside such a label are stroked with their own colour
    thick = [(l["tight"][0] - 2, l["tight"][1] - 2, l["tight"][2] + 2, l["tight"][3] + 2, float(l["thicken"]), l.get("font_px", 99.0))
             for l in getattr(fig, "labels", []) if l.get("thicken")]
    if thick:
        for j, e in enumerate(L):
            try:
                b = _shape_box(ET.fromstring(e))
            except Exception:
                b = None
            if not b:
                continue
            for wx0, wy0, wx1, wy1, d, fp in thick:
                # glyph pieces only: a filled shape of the box (glyphs set along a slanted line touch and form
                # long shapes), or a small piece - not a line that crosses the label's box
                filled = fig.prims[j].get("t") in ("poly", "fill", "dot")
                lim = max(40.0, 2.5 * fp) if filled else max(24.0, 1.5 * fp)
                if b[0] >= wx0 and b[2] <= wx1 and b[1] >= wy0 and b[3] <= wy1 and (b[2] - b[0]) <= lim and (b[3] - b[1]) <= lim:
                    m = re.search(r'stroke-width="([0-9.]+)"', e)
                    if m:
                        e = e[:m.start(1)] + _fmt(float(m.group(1)) + d) + e[m.end(1):]
                    elif "stroke=" not in e:
                        e = e[:-2] + ' stroke="%s" stroke-width="%s" stroke-linejoin="round"/>' % (_hex(fig.cen[fig.prims[j]["col"]]), _fmt(d))
                    break
            L[j] = e
    return L


# ------------------------------------------------------------------ TikZ -> SVG (installed figures)
_P = r"\((-?[0-9.]+),(-?[0-9.]+)\)"
_UNESC = [("\\textbackslash{}", "\\"), ("\\textasciitilde{}", "~"), ("\\textasciicircum{}", "^"), ("\\&", "&"), ("\\%", "%"),
          ("\\$", "$"), ("\\#", "#"), ("\\_", "_"), ("\\{", "{"), ("\\}", "}")]


def _tex_text(s):
    for a, b in _UNESC:
        s = s.replace(a, b)
    return s


def _css_stack(fam, base):
    """the CSS font stack of a TikZ font switch: a system family (as named by fontspec) or the document's own
    \\sffamily / \\rmfamily (Latin Modern + the CJK fonts of ctex's macOS font set)."""
    if base == "rm":
        return ["Latin Modern Roman", "Times New Roman"] + CJK_SERIF + ["serif"]
    if not fam:
        return ["Latin Modern Sans", "Helvetica"] + CJK_FALLBACK + ["sans-serif"]
    fams = [fam] + ([fam[:-len(" Regular")]] if fam.endswith(" Regular") else [])
    return fams + CJK_FALLBACK + ["sans-serif"]


def from_tikz(tex, fig):
    """read an installed TikZ figure: its shapes as SVG elements, its labels as nodes (text, colour, position,
    size, bold, font stack, rotation).  Coordinates become source pixels with y down; the header gives the
    colours and the font families.  fig.svgcols is set."""
    cols, fonts, unit = {}, {}, None
    body, nodes = [], []
    for raw in open(tex, encoding="utf-8"):
        ln = raw.rstrip("\n")
        m = re.match(r"\\definecolor\{([A-Za-z0-9]+)\}\{HTML\}\{([0-9A-Fa-f]{6})\}", ln)
        if m:
            cols[m.group(1)] = "#" + m.group(2).upper()
            continue
        m = re.search(r"\\newfontfamily\\figfontH([a-z]+)\[BoldFont=\{[^}]*\}\]\{([^}]*)\}", ln)
        if m:
            fonts[m.group(1)] = m.group(2)
            continue
        m = re.search(r"x=([0-9.]+)pt, y=", ln)
        if m:
            unit = float(m.group(1))
            continue
        m = re.match(r"\\node\[([^\]]*)\] at %s \{(.*)\};" % _P, ln)
        if m:
            x, y = float(m.group(2)), -float(m.group(3))
            opts = dict(o.split("=", 1) for o in m.group(1).split(",") if "=" in o)
            fm = re.search(r"\\(sf|rm)family(?:\\figfontH([a-z]+))?(\\bfseries)?\\fontsize\{([0-9.]+)\}", opts["font"])
            nodes.append({"text": _tex_text(m.group(4)), "col": opts["text"], "x": x, "y": y, "size": float(fm.group(4)),
                          "bold": bool(fm.group(3)), "famname": "\\figfontH" + (fm.group(2) or ""),
                          "family": _css_stack(fonts.get(fm.group(2)) if fm.group(2) else None, fm.group(1)),
                          "rotate": float(opts["rotate"]) if "rotate" in opts else 0, "i": len(nodes)})
            continue
        m = re.match(r"\\(draw|fill)\[([^\]]*)\]\s*(.*?);\s*$", ln)
        if not m:
            if ln.startswith("\\draw") or ln.startswith("\\fill") or ln.startswith("\\node"):
                raise ValueError("unparsed line in %s: %s" % (tex, ln[:80]))
            continue
        kind, opts, rest = m.group(1), m.group(2).split(","), m.group(3)
        col = cols[opts[0]]
        optstr = ",".join(opts)
        wm = re.search(r"line width=([0-9.]+)pt", optstr)
        width = float(wm.group(1)) / unit if wm else 1.0
        evenodd = "even odd rule" in opts
        dash = None
        dm = re.search(r"dash pattern=on ([0-9.]+)pt off ([0-9.]+)pt", ",".join(opts))
        if dm:
            dash = (float(dm.group(1)) / unit, float(dm.group(2)) / unit)
        cm = re.match(r"%s circle \[radius=([0-9.]+)\]$" % _P, rest)
        rm = re.match(r"%s rectangle %s$" % (_P, _P), rest)
        em = re.match(r"%s ellipse \[x radius=([0-9.]+), y radius=([0-9.]+)\]$" % _P, rest)
        if cm:
            cx, cy = float(cm.group(1)), -float(cm.group(2))
            body.append('<circle cx="%s" cy="%s" r="%s" fill="%s"/>' % (_fmt(cx), _fmt(cy), _fmt(float(cm.group(3))), col))
        elif rm:
            (x0, y0), (x1, y1) = [(float(a), -float(b)) for a, b in re.findall(_P, rest)]
            body.append('<rect x="%s" y="%s" width="%s" height="%s" fill="%s"/>' % (_fmt(x0), _fmt(y0), _fmt(x1 - x0), _fmt(y1 - y0), col))
        elif em:
            body.append('<ellipse cx="%s" cy="%s" rx="%s" ry="%s" fill="%s"/>' % (_fmt(float(em.group(1))), _fmt(-float(em.group(2))), _fmt(float(em.group(3))), _fmt(float(em.group(4))), col))
        else:
            rings = [[(float(a), -float(b)) for a, b in re.findall(_P, part)] for part in rest.split("-- cycle")]
            rings = [r for r in rings if r]
            if kind == "fill" and len(rings) == 1:
                body.append('<polygon points="%s" fill="%s"/>' % (_pts(rings[0]), col))
            elif kind == "fill":
                body.append('<path d="%s" fill="%s" fill-rule="evenodd"/>' % (" ".join("M " + _poly_pts(r) + " Z" for r in rings), col))
            else:
                st = _stroke(col, width) + (' stroke-dasharray="%s %s"' % (_fmt(dash[0]), _fmt(dash[1])) if dash else "") + ' stroke-linejoin="round"'
                if len(rings) == 1:
                    body.append('<polyline points="%s" fill="none" %s/>' % (_pts(rings[0]), st))
                else:
                    body.append('<path d="%s" fill="none" %s/>' % (" ".join("M " + _poly_pts(r) + " Z" for r in rings), st))
    if unit is None or abs(unit - fig.unit) > 1e-4:
        raise ValueError("%s: unit %s differs from the source placement %s" % (tex, unit, fig.unit))
    fig.svgcols = cols
    return body, nodes


# Strokes the decomposition lost inside a label's box (the box was cut out of the drawing before the
# strokes were traced) and that the SVG restores by hand: (x0, y0, x1, y1, colour, width in px).
DROP_LABELS = {"p321_f0": ["已到最后一级、•排他性指示位"]}    # OCR boxes without any text: a rule and an arrow only
PATCHES = {
    # p322_f1: the right border is black in the source (x 2045-2046, full height); the palette gave it navy
    "p322_f1": [(2046.0, 0.0, 2046.0, 637.0, "#000000", 2.0)],
    # p321_f0: the arrow head at (333-349, 231-249) is a triangle on a 3 px bar pointing at the vertical line
    # x 351-353; the decomposition drew a diamond.  White it out, then the shaft, the triangle.
    "p321_f0": [("poly", [(330.0, 229.5), (350.5, 229.5), (350.5, 251.0), (330.0, 251.0)], "#FFFFFF", "fill"),
                (326.0, 240.5, 351.5, 240.5, "#1B1A1A", 3.0),
                ("poly", [(333.5, 230.5), (333.5, 249.5), (349.5, 240.0)], "#1B1A1A", "fill")],
    # p317_f1: the header rule (y 198-200) alternates black and navy under the header cells; the black runs
    # 846-1061, 1443-1508, 1962-1978 (y 199.5) and 2453-2752 (y 200.5) came out navy
    "p317_f1": [(846.0, 199.5, 1061.5, 199.5, "#1B1A19", 3.0), (1443.0, 199.5, 1508.5, 199.5, "#1B1A19", 3.0),
                (1962.0, 199.5, 1978.5, 199.5, "#1B1A19", 3.0), (2453.0, 200.5, 2752.5, 200.5, "#1B1A19", 3.0)],
    # p317_f0: the first 17 px of the rule at y 280-282 sat inside the "• MAPT Block基地址" label box
    "p317_f0": [(1373.5, 281.0, 1391.0, 281.0, "#1A1918", 3.0)],
    "p315_f0": [(1113.1, 232.0, 1113.1, 701.0, "#111741", 5.1),
                (2024.5, 442.0, 2024.5, 1040.0, "#482E28", 5.0)],   # right border of the Entry column: drawn 2 px wide, 5 px in the source       # the upper half of a divider drawn at half width
    "p314_f0": [(1565.5, 693.0, 1565.5, 768.0, "#010101", 3.0),        # the frame line behind "▶ Stage 2"
                (1210.5, 415.25, 1209.5, 824.75, "#010101", 3.0)],      # the divider drawn at half its 3 px width
}

# Labels of installed TikZ figures whose node sits visibly off the source text (its box had taken in a
# neighbouring stroke when the node was placed): label index -> (x, y) in source pixels.
NODE_FIX = {
    "p317_f0": {10: (1584.5, 444.6)},                                     # "[m:m]", 12 px right of its glyphs
}


def patch_body(name):
    """hand-made corrections drawn on top of the body: (x0, y0, x1, y1, colour, width) lines, or
    ("poly", [(x, y), ...], colour, "fill" | width) polygons."""
    out = []
    for p in PATCHES.get(name, []):
        if p[0] == "poly":
            pts = " ".join("%s,%s" % (_fmt(x), _fmt(y)) for x, y in p[1])
            out.append('<polygon points="%s" fill="%s" stroke="none"/>' % (pts, p[2]) if p[3] == "fill" else
                       '<polygon points="%s" fill="none" stroke="%s" stroke-width="%s" stroke-linejoin="round"/>' % (pts, p[2], _fmt(p[3])))
        else:
            x0, y0, x1, y1, col, w = p
            out.append('<line x1="%s" y1="%s" x2="%s" y2="%s" stroke="%s" stroke-width="%s"/>' % (
                _fmt(x0), _fmt(y0), _fmt(x1), _fmt(y1), col, _fmt(w)))
    return out


def near_label_gaps(fig, ren):
    """ink of the source inside the label windows but outside the label boxes (tight +- 3 px) that the render
    lacks, or the render has in excess: (label index, missing px, excess px) where either exceeds 30 px.
    The comparison proper leaves the label windows out, so a stroke lost inside one is otherwise unseen."""
    out = []
    dark = lambda a: a.min(axis=2) < 150
    S, R = dark(np.asarray(fig.img).astype(np.uint8)), dark(ren)
    wins, _ = T.label_windows(fig)
    for i, L in enumerate(fig.labels):
        x0, y0, x1, y1 = wins[i]
        core = (int(max(x0, L["tight"][0] - 3)), int(max(y0, L["tight"][1] - 3)), int(min(x1, L["tight"][2] + 3)), int(min(y1, L["tight"][3] + 3)))
        m = np.ones((y1 - y0, x1 - x0), bool)
        m[core[1] - y0:core[3] - y0, core[0] - x0:core[2] - x0] = False
        O, Rr = S[y0:y1, x0:x1] & m, R[y0:y1, x0:x1] & m
        miss, extra = int((O & ~Rr).sum()), int((Rr & ~O).sum())
        if max(miss, extra) > 30:
            out.append((i, miss, extra))
    return out


_HALO = re.compile(r'<(line|polyline|polygon|path|rect|circle)\b([^>]*)>')
_LUM = lambda h: (int(h[1:3], 16) + int(h[3:5], 16) + int(h[5:7], 16)) / 3.0


def drop_halo(svg_text):
    """the stroke primitives in the colour of the JPEG ringing (at or above T.INK_MAX) carry no visible ink:
    left in, they halve the element count of a figure an editor has to wade through and show as pale ghosts
    around the glyphs and lines at high zoom.  Filled shapes are kept whatever their colour."""
    def keep(m):
        a = m.group(2)
        st = re.search(r'stroke="(#[0-9A-Fa-f]{6})"', a)
        if st and not re.search(r'fill="(?!none)', a) and _LUM(st.group(1)) >= T.INK_MAX:
            return ""
        return m.group(0)
    return _HALO.sub(keep, svg_text)


def emit_svg(fig, nodes, out_svg, head=None, body=None):
    """the figure as SVG: one element per primitive, then one <text> per label (anchored at its centre)"""
    u = fig.unit
    wpt, hpt = fig.W * u * 72.0 / 72.27, fig.H * u * 72.0 / 72.27
    L = ['<?xml version="1.0" encoding="UTF-8"?>',
         "<!-- SVG figure redrawn from %s (%d x %d px); coordinates are source pixels, 1 px = %.5f pt; origin top-left, y down -->"
         % (os.path.basename(fig.path), fig.W, fig.H, u)]
    L += [h for h in (head or []) if h]
    L.append('<svg xmlns="http://www.w3.org/2000/svg" width="%.3fpt" height="%.3fpt" viewBox="0 0 %d %d">' % (wpt, hpt, fig.W, fig.H))
    L += (body if body is not None else body_from_fig(fig)) + patch_body(fig.name)
    for n in nodes:
        text = " ".join(str(n["text"]).split())          # TeX ignores runs of spaces and spaces at the ends
        size = n["size"] / u
        yb = baseline(n, u)
        rot = n.get("rotate") or 0
        a = ' transform="translate(%s %s) rotate(%s)"' % (_fmt(n["x"]), _fmt(n["y"]), _fmt(-rot)) if rot else ""
        tx, ty = ("0", _fmt(yb - n["y"])) if rot else (_fmt(n["x"]), _fmt(yb))     # in the text's own frame
        b = ' font-weight="bold"' if n["bold"] else ""
        if fig.labels[n["i"]].get("italic") if (n.get("i") is not None and n["i"] < len(fig.labels)) else False:
            b += ' font-style="italic"'
        L.append('<text x="%s" y="%s" font-family="%s" font-size="%.2f"%s fill="%s" text-anchor="middle"%s>%s</text>' % (
            tx, ty, css_family(n), size, b, node_colour(fig, n), a, _esc(text)))
    L.append("</svg>")
    text = drop_label_halos(fig, drop_halo("\n".join(L)))
    fig.stats["halo_in_labels"] = _halo_in_labels
    open(out_svg, "w", encoding="utf-8").write(text + "\n")
    return out_svg


def _shape_box(e):
    """bbox of a plain SVG shape from its attributes (None for anything else)"""
    xs, ys = [], []
    for a, b in (("x1", "y1"), ("x2", "y2"), ("cx", "cy")):
        if e.get(a) is not None:
            xs.append(float(e.get(a)))
            ys.append(float(e.get(b)))
    if e.get("x") is not None and e.get("width") is not None:
        w, h = float(e.get("width")), float(e.get("height"))
        xs += [float(e.get("x")), float(e.get("x")) + w]
        ys += [float(e.get("y")), float(e.get("y")) + h]
    r = e.get("r")
    if r is not None and xs:
        xs += [xs[0] - float(r), xs[0] + float(r)]
        ys += [ys[0] - float(r), ys[0] + float(r)]
    d = e.get("d") or e.get("points")
    if d:
        nums = [float(v) for v in re.findall(r"-?[0-9.]+", d)]
        xs += nums[0::2]
        ys += nums[1::2]
    return (min(xs), min(ys), max(xs), max(ys)) if xs and ys else None


_halo_in_labels = 0


def drop_label_halos(fig, svg_text):
    """small light shapes (mean channel >= 160) that lie inside a label window: the grey blur of a low
    resolution JPEG around a glyph, which the decomposition turned into filled "ghost glyphs" behind the
    text.  Label windows are left out of every comparison, so nothing measured depends on them."""
    global _halo_in_labels
    _halo_in_labels = 0
    try:
        wins = T.label_windows(fig)[0]
    except Exception:
        return svg_text
    if not wins:
        return svg_text
    keep_wins = [w for w, L in zip(wins, fig.labels) if L.get("outline")]      # traced glyphs stay, however faint
    out = []
    for ln in svg_text.split("\n"):
        if ln.startswith("<") and 'fill="' in ln or (ln.startswith("<") and 'stroke="' in ln):
            try:
                e = ET.fromstring(ln)
            except ET.ParseError:
                out.append(ln)
                continue
            cols = [e.get("fill"), e.get("stroke")]
            lums = [_LUM(c) for c in cols if c and c != "none"]
            b = _shape_box(e)
            if lums and min(lums) >= 160 and b:
                x0, y0, x1, y1 = b
                for wx0, wy0, wx1, wy1 in [w for w in wins if w not in keep_wins]:
                    if wx0 - 2 <= x0 and x1 <= wx1 + 2 and wy0 - 2 <= y0 and y1 <= wy1 + 2 \
                            and (x1 - x0) * (y1 - y0) <= 2.0 * (wx1 - wx0) * (wy1 - wy0):
                        _halo_in_labels += 1
                        break
                else:
                    out.append(ln)
                continue
        out.append(ln)
    return "\n".join(out)


# ------------------------------------------------------------------ labels
def match_labels(fig, nodes):
    """fig.labels in node order, for a figure whose text is already settled (read from its TikZ version):
    every node takes the decomposed label whose tight box holds its centre (the nearest one if several),
    or a tight box of the source ink around its centre when the decomposition found none.  Decomposed
    labels without a node are not text in the settled figure (they are drawn as shapes) and are dropped:
    compared as shape, they no longer open a label window."""
    old, out, used = list(fig.labels), [], set()
    for n in nodes:
        cx, cy = n["x"], n["y"]
        best = None
        for j, L in enumerate(old):
            tx0, ty0, tx1, ty1 = L["tight"]
            if j not in used and tx0 - 4 <= cx <= tx1 + 4 and ty0 - 4 <= cy <= ty1 + 4:
                d = abs(cx - (tx0 + tx1) / 2) + abs(cy - (ty0 + ty1) / 2)
                if best is None or d < best[0]:
                    best = (d, j)
        if best:
            used.add(best[1])
            out.append(old[best[1]])
            continue
        s = n["size"] / fig.unit
        hw, hh = 0.35 * s * max(1, len(n["text"])) + 4, 0.8 * s + 3
        x0, y0 = int(max(0, cx - hw)), int(max(0, cy - hh))
        x1, y1 = int(min(fig.W, cx + hw + 1)), int(min(fig.H, cy + hh + 1))
        bgc = np.array([255., 255., 255.], np.float32)
        col = np.array([int(node_colour(fig, n)[i:i + 2], 16) for i in (1, 3, 5)], np.float32)
        Z = F.cov(fig.img[y0:y1, x0:x1], col, bgc) > 0.5
        ys, xs = np.nonzero(Z)
        tight = [x0 + xs.min(), y0 + ys.min(), x0 + xs.max() + 1, y0 + ys.max() + 1] if len(xs) else [cx - hw, cy - hh, cx + hw, cy + hh]
        out.append(dict(text=n["text"], conf=0.0, bg=-1, bgc=bgc, col=col, ink=int(len(xs)), tight=tight,
                        nglyph=max(1, len(n["text"])), obox=tuple(tight), rot=0, rr_rot=[]))
    fig.labels = out
    return out


# ------------------------------------------------------------------ alignment
def render_box(fig, ren, L, n, excl=None):
    """the ink box of a label as rendered: the ink pieces of the label's colour that lie mostly inside the
    box the node's text occupies (its centre, its advance width, its ink height) and are not larger than
    that box by a third - the rules, borders and neighbours' glyphs that run through it are left out.
    None when nothing reaches the box."""
    size = n["size"] / fig.unit
    faces = _node_faces(n)
    A, D = ink_extents(n["text"], faces) if faces else (0.72, 0.22)
    tw, th = text_width(n) * size, (A + D) * size
    if n.get("rotate"):                       # type on its side: the advance runs along y, the ink height along x
        tw, th = th, tw
    hw, hh = tw / 2 + 3, th / 2 + 3
    cx, cy = n["x"], n["y"]
    g = 6
    x0, y0 = int(max(0, math.floor(cx - hw - g))), int(max(0, math.floor(cy - hh - g)))
    x1, y1 = int(min(fig.W, math.ceil(cx + hw + g))), int(min(fig.H, math.ceil(cy + hh + g)))
    R = F.cov(ren[y0:y1, x0:x1], L["col"], L["bgc"]) > 0.5
    if excl is not None:                        # the type of the neighbouring labels (a line right above or below)
        R &= ~excl[y0:y1, x0:x1]
    if not R.any():
        return None
    nc, lab, st, _ = cv2.connectedComponentsWithStats(R.astype(np.uint8), connectivity=8)
    bx0, by0, bx1, by1 = cx - hw - x0, cy - hh - y0, cx + hw - x0, cy + hh - y0
    keep = np.zeros(nc, bool)
    for k in range(1, nc):
        ax, ay, aw, ah = st[k, :4]
        iw, ih = max(0, min(ax + aw, bx1) - max(ax, bx0)), max(0, min(ay + ah, by1) - max(ay, by0))
        if iw * ih >= 0.6 * max(1, aw * ah) and aw <= 1.3 * (bx1 - bx0) and ah <= 1.3 * (by1 - by0):
            keep[k] = True
    if not keep.any():
        return None
    ys, xs = np.nonzero(keep[lab])
    return [float(xs.min() + x0), float(ys.min() + y0), float(xs.max() + x0 + 1), float(ys.max() + y0 + 1)]


def settle_boxes(fig, ren, nodes, verbose=False):
    """the label boxes of a settled figure (text read from its TikZ version): where the decomposition's box
    of a label is much larger than the box its rendered text occupies, it takes in neighbouring strokes
    (a frame line joined to the glyphs by weak JPEG pixels) and is replaced by the rendered box, so that
    the comparison measures the glyphs alone.  Also records, per node, the centre offset of its rendered
    ink against the source's (n["d"])."""
    boxes = [tuple(int(round(v)) for v in L["tight"]) for L in fig.labels[:len(nodes)]]
    for i, n in enumerate(nodes):
        if i >= len(fig.labels):
            break
        L = fig.labels[i]
        if isinstance(L.get("rot"), float):
            n["d"] = None                           # a line of type set along a slant: its ink box is not the box of its advance
            continue
        excl = np.zeros((fig.H, fig.W), bool)
        for j, (ax0, ay0, ax1, ay1) in enumerate(boxes):
            if j != i:
                excl[max(0, ay0 - 3):ay1 + 3, max(0, ax0 - 3):ax1 + 3] = True
        rb = render_box(fig, ren, L, n, excl)
        if rb is None:
            n["d"] = None
            continue
        tx0, ty0, tx1, ty1 = L["tight"]
        n["d"] = [((rb[0] + rb[2]) - (tx0 + tx1)) / 2.0, ((rb[1] + rb[3]) - (ty0 + ty1)) / 2.0]
        if (ty1 - ty0) > 1.45 * (rb[3] - rb[1]) and (tx1 - tx0) > 1.15 * (rb[2] - rb[0]):      # grown on both sides
            n["d"] = [((rb[0] + rb[2]) - (n["x"] * 2)) / 2.0, ((rb[1] + rb[3]) - (n["y"] * 2)) / 2.0]
            n["box"] = "render"
            L["tight"] = list(rb)
            if verbose:
                print("  label %d %r: box %s -> rendered box %s" % (i, n["text"], [round(v) for v in (tx0, ty0, tx1, ty1)], [round(v) for v in rb]))


# ------------------------------------------------------------------ pipeline
# readings settled against the source pixels by eye (step-1 dumps), where the OCR and the vocabulary
# together could not get there: {bitmap: {old text: new text}}.
LABEL_CUT = {                                          # pixel boxes handed from a label back to the shapes
    "p325_f0": [(1050, 308, 1101, 332)],               # the pointer before "权限校验未通过"
    "p313_f1": [(2106, 549, 2130, 590)],                # arrow head before 根据PA进行访问 (the rule beside it crosses the label)
    "p300_f0": [(324, 142, 335, 153)],                  # the pointer between the two lines • PA / •UBPU架构属性
}
# readings that a re-reading keeps changing (a glyph the OCR cannot make out): the label is traced as
# vector outlines, faithful to the original, instead of being printed as a text whose reading is in doubt
OUTLINE = {
}

TEXT_FIX = {
    "p313_f1": {"Stage 2 only": "Stage 2 Only",         # the O is as tall as the l (x 1026-1285, y 86-128)
                "Stage 1 only": "Stage 1 Only",         # same (x 1762-2018, y 505-546); the chapter has no lower-case only
                "TokenID -": "TokenID"},               # the dash is the arrow after the word (x 673-729, y 629-648)
    "p300_f0": {"• •P": "• PA",                         # the pointer was read as a second bullet
                "•UBPU架构": "•UBPU架构属性",             # UBPU confirmed glyph by glyph (x 346-470, y 149-162)
                "MA": "MATT"},                          # re-read 4 of 4
    "p325_f0": {"相同、枚": ("相同", (984, 27, 1052, 63)),                 # two glyphs confirmed (x 984-1052, y 27-63)
                "作日1 权限校验通过": ("权限校验通过", (1118, 56, 1342, 92)),   # the line inside the frame
                "▶ 权限校验未通过": ("权限校验未通过", (1102, 304, 1393, 340))},
    "p315_f0": {"BlOCK": "Block",                         # small caps: B-l-o-c-k (x 906-1090, y 144-199)
                "LX": None,                               # the "l x" of the line below, OCR'd apart
                "MAPT@1786,971": "Entry"},                 # the lowest Entry cell: the text of its three siblings
                                                                 # (the big "MAPT" cell at x 894-1117, y 749-797 is read right)
    "p302_f0": {"NS_S2_MAII[51:32]": "NS_S2_MATT[51:32]",   # the TT read as II (x 1326-1560, y 1326-1357)
                "S_S2__MAII[31:4]": "S_S2_MATT[31:4]",      # same, one underscore (x 846-1070, y 1370-1401)
                "TCTL_PTR[51:32]": "TCT_PTR[51:32]"},       # TCT + underscore (x 1300-1580, y 716-748)
    "p317_f0": {"• MAPT Block基地址!": "• MAPT Block基地址",      # the "!" was the start of the rule at y 280-282 (x 1373-1467)
                "• MAPT Block Size l": "• MAPT Block Size",     # no letter after "Size": that bar is the right side of the e
                "[m:m]": "[m:m]"},                             # read glyph by glyph from the source pixels (x 1543-1615, y 433-458)
}


# pixel-verified readings of the register-type diagrams (source pixels read glyph by glyph, cross-checked with the
# vocabulary of chapters/ch09.tex: table 9-1 uses the short names RTGS/FBR/FBS/HAF/HDF; MAPT_BBA/MAPT_BTA/MATTR0/1,
# TokenVal0/TokenVal1, Next_Level_Offset, UBA[47:39]/[38:30]/[29:21]/[20:12], "Stage x Only", MAPTE.Next_Level_Offset)
TEXT_FIX.update({
    "p308_f1": {"E Bit": "E_Bit",                       # stacked E _ B i t (x 732-764, y 128-206)
                "IMIPL_DEF": "IMPL_DEF",                # x 1211-1340, y 411-441: I M P L _ D E F
                "MAIIBA[31:4]": "MATTBA[31:4]",         # x 852-990, y 562-584: M A T T B A
                "MAIIRO[31:0]": "MATTR0[31:0]",         # x 973-1110, y 1633-1655: M A T T R 0
                "MAIIR1[31:0]": "MATTR1[31:0]",
                "MAPT _BBA[47:32]": "MAPT_BBA[47:32]"},
    "p322_f0": {"E Bit": "E_Bit",
                "Next Level Offset[29:20]": "Next_Level_Offset[29:20]",
                "Limit「20:01": "Limit[20:0]",          # x 1335-1489, y 478-506: L i m i t [ 2 0 : 0 ]
                "TokenVall": "TokenVal0"},              # x 1150-1160: an oval 0
    "p322_f1": {"E Bit": "E_Bit",
                "Limit[20:01": "Limit[20:0]",
                "IMPL#45": None,                        # "IMPL_DEF" was split into IMPL / _ / DEF (x 153-317, y 527-552)
                "DEF#46": ("IMPL_DEF", (153, 527, 317, 552))},
    "p322_f2": {"E Bit": "E_Bit",
                "TokenVall#48": "TokenVal0",            # oval 0 at x 1150-1160, y 555-577
                "TokenVall#50": "TokenVal1"},           # a flagged 1 at x 1146-1154, y 594-616
    "p317_f1": {"Block A.MAPT_ _BA+": "Block A MAPT_BA+",     # x 1524-1975, y 52-84 (+ is a plus sign)
                "L1_MAPTE_Next-": "L1 MAPTE.Next_",           # x 1555-1926, y 97-130, underscore at y 88-90
                "Offset#7": ("Level_Offset", (1616, 143, 1854, 202)),   # underscore at y 198-201
                "Level#8": None,
                "MAPTE_Next-": "MAPTE.Next_",                 # vertical cells at x 2300-2333 / 688-721
                "C.MAPT": "L3_MAPT",                          # rotated cell x 2471-2504, y 445-624
                "A.MAPT": "L1_MAPT",                          # rotated cell x 870-903, y 478-656
                "L2#42": "L1", "10#43": "L0", "LO": "L0",
                "38:30.": "[38:30]", "47:39.": "[47:39]", "20:12.": "[20:12]", "29:21": "[29:21]"},
    "p321_f0": {"LO MAPT": "L0 MAPT", "29:21]": "[29:21]",
                "•谄六": ("未通过", (3036, 1176, 3106, 1208)),  # second line under 地址范围校验: 未 通 过
                "已到最后一级、•排他性指示位#46": None,       # phantom: a rule (y 664) and an arrowhead, no glyphs
                "•TokenValue": "• TokenValue", "•排他性指示位": "• 排他性指示位"},
    "p314_f1": {"(IPA": "(IPA)", "(PA": "(PA)", "IPA": "(IPA)"},   # the parentheses are spaced wide in the source
})


# the two bit-field strips that were embedded bitmaps inside vector fragments (figure 9-9 and the
# one after table 9-x): their field names were read from the glyphs pixel by pixel and checked against
# table 9-1 (MAPT_BA [47:5], MAPT_BS) and the L2TCTPtr row of table 9-x ([51:12], drawn as [31:12] and
# [51:32]); the OCR loses the brackets and the underscores that sit on the rules
TEXT_FIX.update({
    "p316_f1": {"@236,100": ("MAPT_BS", (160, 87, 313, 114)),          # M A P T _ B S, glyphs x 160..312, y 87..113
                "@1563,100": ("MAPT_BA[47:32]", (1436, 87, 1691, 114))},  # M A P T _ B A [ 4 7 : 3 2 ]
    "p313_f0": {"@349,30": ("L2TCTPtr[31:12]", (289, 22, 411, 37)),    # L2TCTPtr [31:12], x 289..409
                "@714,50": ("L2TCTPtr[51:32]", (640, 41, 788, 56))},   # L2TCTPtr [51:32], x 640..787
})

# ---- the chapter-by-chapter pass over the whole library (ch02 ... appI); every entry was read from
# the source glyphs and checked against the words of its chapter
TEXT_FIX.update({
    "p402_f1": {"UTE|": "UTEI", "UTEl": "UTEI", "UTE1": "UTEI", "UTEO": "UTEI",
                  "可信护展组件": "可信扩展组件"},      # 图 11-5: the chapter writes UTEI / HTEI and 可信扩展组件;
    "p020_f0": {"多Entity协办同": "多Entity协同"},      # ch02: two glyphs after Entity (x 335-360 协, 362-400 同), 协同 is the chapter's word
    # ch04, figure 4-3 (DLLDP / DLLDB / Flit): small type of ~9 px; the words follow ch04.tex:115-120 - "每个
    # Flit 大小固定为 20 Bytes", "每个 DLLDB 的最大长度为 32 Flits", "切分为最多 16 个 DLLDB"
    # ch04, figure 4-37 "CRC 模式定界流程" (1446 x 2048, type 8.5 pt): every reading below was taken from the
    # cells of its glyphs at full resolution - "S O P / S O B ," (x 520-730, y 1325-1366), "E O P / E O B  F l i t"
    # (x 369-607, y 1410-1442), the second word of label 15 is D L L D B: its B (x 497-512) matches the B of
    # "SOB" (0.998) and not a P (0.261); the branches of the diamonds read 是 / 否 (香 never occurs in the document)
    "p113_f1": {"IFlit20Bytes": "1Flit20Bytes"},                       # same drawing as figure 4-3 (ch04.tex:115-120)
    "p131_f0": {"默认收到第一个FIt为SOP /SOB,": "默认收到第一个Flit为SOP/SOB，",      # Flit is the word of the chapter (241 times)
                "默认收到第一个Flit为SO P/50B,": "默认收到第一个Flit为SOP/SOB，",
                "默认收到第一个Flit为SOP SSOB，": "默认收到第一个Flit为SOP/SOB，",
                "默认收到第一个Flit为SOP SSOB,": "默认收到第一个Flit为SOP/SOB，",
                "根据PLENGTH CLENGTH信息等": "根据PLENGTH/CLENGTH信息等",       # re-read 2 of 2: "/CLENGTH"
                "根据PLENGTH /CLENGTH信息等": "根据PLENGTH/CLENGTH信息等",
                "待EOPEEOB F |it": "待EOP/EOB Flit", "待EOPEOB F Iit": "待EOP/EOB Flit",
                "待EOPEOB F lit": "待EOP/EOB Flit", "待EOPEOB Flit": "待EOP/EOB Flit",
                "接收到EOPEEOB F |it": "接收到EOP/EOB Flit", "接收到EO PEOB F lit": "接收到EOP/EOB Flit",
                "接收到EOPEOB F Iit": "接收到EOP/EOB Flit",
                "对D LLCBALLDB 做CRC校验": "对DLLCB/DLLDB做CRC校验",      # x 262-512: D L L C B / D L L D B, then 做
                "对D LLCB/LLDB 做CRC校验": "对DLLCB/DLLDB做CRC校验",
                "丢弃整个D DLLCB/DLLDB并发起重传": "丢弃整个DLLCB/DLLDB并发起重传",
                "香": "否"},
    "p112_f0": {"Pavbad": "Payload", "Paybad": "Payload", "Pau bad": "Payload",       # the Payload of every block
                "Link PacketHeader": "Link Packet Header", "Link Bbck Header": "Link Block Header",
                "Link Bbcb Header": "Link Block Header", "Link Count IH eade": "Link Control Header",
                "1F l20Bytes": "1Flit20Bytes",
                "M ax16 Q DLLDB": "Max 16 DLLDB", "M ax0 LL0 B S ze 32 F 1its": "Max DLLDB Size 32 Flits",
                "0 DLLDB Sie 32 F bits": "DLLDB Size 32 Flits", "D LL0 B Sie 32 F bits": "DLLDB Size 32 Flits",
                "D LL0 B Sze3Flis": "DLLDB Size 3 Flits"},
    # words the document writes otherwise (found by the label audit once identifiers had to be words of the document):
    "p318_f1": {"TokenVall": "TokenValue"}, "p321_f1": {"TokenVall": "TokenValue"},      # ch09: TokenValue, 15 times
    "p321_f2": {"TokenVall": "TokenValue"},
    "p334_f0": {"128-bit ElD": "128-bit EID", "20-bit ElD": "20-bit EID"},               # ch10: EID, 20 times
})


def apply_text_fix(fig, nodes):
    """settle the readings listed in TEXT_FIX; returns [(old, new)] applied"""
    done = []
    rules = TEXT_FIX.get(fig.name, {})
    if not rules:
        return done, nodes
    by_index = len(fig.labels) == len(nodes)
    keep_nodes, keep_labels, fixed = [], [], []
    # "text@x,y" pins a reading to the one label nearest that point (within 60 x 40 px); "" = any reading there
    near = {}
    for rk in rules:
        if "@" in rk:
            rt, pos = rk.split("@")
            px, py = (float(v) for v in pos.split(","))
            cand = [(abs(n["x"] - px) + abs(n["y"] - py), k) for k, n in enumerate(nodes)
                    if rt in ("", "*", n["text"]) and abs(n["x"] - px) <= 60 and abs(n["y"] - py) <= 40]
            if cand:
                near[rk] = min(cand)[1]
    for k, n in enumerate(nodes):
        L = fig.labels[k] if by_index else None
        hit = None
        for rk in rules:                                      # "text#index" / "text@x,y" pin a reading to one label
            if "#" in rk and by_index:
                rt, ri = rk.rsplit("#", 1)
                if int(ri) == k and rt in ("*", n["text"]):
                    hit = rk
                    break
            if "@" in rk and near.get(rk) == k:
                hit = rk
                break
        t = rules[hit] if hit else rules.get(n["text"])
        if t is None and (hit or n["text"] in rules):         # a reading that belongs to a neighbouring label: dropped
            done.append((n["text"], None))
            continue
        if t is not None:
            done.append((n["text"], t))
            box = None
            if isinstance(t, tuple):                          # (text, the box of its glyphs in source pixels)
                t, box = t
                if L is not None:
                    L["tight"] = [float(v) for v in box]
            same = t == n["text"]
            n["text"] = t
            if L is not None:
                L["text"] = t
                L["manual"] = True                     # judged as read from the source pixels by hand
                L["nglyph"] = max(1, len(t))
            b = L["tight"] if L is not None else None
            if box is not None:
                fixed.append((n, box))
            if not same and b is not None and L is not None:
                bx0, by0 = max(0, int(b[0]) - 2), max(0, int(b[1]) - 2)       # 2 px of air around the box
                bx1, by1 = min(fig.W, int(math.ceil(b[2])) + 2), min(fig.H, int(math.ceil(b[3])) + 2)
                if getattr(fig, "_cc", None) is None:              # connected components of the whole ink, once per figure
                    ink = (np.sqrt(((fig.img.astype(np.float32) - np.array([255, 255, 255], np.float32)) ** 2).sum(axis=2)) > 70).astype(np.uint8)
                    fig._cc = cv2.connectedComponentsWithStats(ink, connectivity=8)
                nc, cc, st, _ = fig._cc
                inside = np.unique(cc[by0:by1, bx0:bx1])
                def _glyph(k):                          # a glyph: wholly inside the window (a rule line or the cell grid
                    x, y, w, h = (int(v) for v in st[k, :4])   # is part of a component that reaches out of it), neither
                    return (k > 0 and w >= 3 and h >= 8 and int(st[k, 4]) >= 0.15 * w * h and max(w, h) <= 4 * min(w, h)   # a frame is not a glyph
                            and x >= bx0 and y >= by0 and x + w <= bx1 and y + h <= by1)
                hs = [int(st[k, 3]) if not n["rotate"] else int(st[k, 2]) for k in inside if _glyph(int(k))]
                if hs and box is not None and 0 < abs(n["rotate"]) < 45:   # slanted type: centred in its box, sized by its width
                    bw = box[2] - box[0]
                    n["x"], n["y"] = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
                    n["size"] = bw / math.cos(math.radians(n["rotate"])) / max(0.5, text_width(n)) * fig.unit
                elif hs and not n["rotate"]:           # centred on the label's glyphs again, their size from their ink
                    mh = max(set(hs), key=lambda h: sum(1 for v in hs if abs(v - h) <= max(2, 0.1 * h)))
                    sel = [int(k) for k in inside if _glyph(int(k)) and (st[k, 3] if not n["rotate"] else st[k, 2]) >= 0.6 * mh]
                    gy0, gy1 = min(st[k, 1] for k in sel), max(st[k, 1] + st[k, 3] for k in sel)
                    gx0, gx1 = min(st[k, 0] for k in sel), max(st[k, 0] + st[k, 2] for k in sel)
                    n["x"], n["y"] = (gx0 + gx1) / 2.0, (gy0 + gy1) / 2.0
                    A, D = ink_extents(t, _node_faces(n))
                    n["size"] = (gy1 - gy0) / max(0.3, A + D) * fig.unit
        keep_nodes.append(n)
        if L is not None:
            keep_labels.append(L)
    if fixed:                                             # another reading inside the box of a settled one
        def _inside(n):                                   # is a fragment of the same field: dropped with its label
            return any(n is not m and b[0] <= n["x"] <= b[2] and b[1] <= n["y"] <= b[3] for m, b in fixed)
        pairs = [(n, L) for n, L in zip(keep_nodes, keep_labels) if not _inside(n)]
        done += [(n["text"], None) for n in keep_nodes if _inside(n)]
        keep_nodes = [n for n, L in pairs]
        keep_labels = [L for n, L in pairs]
    if by_index and len(keep_labels) != len(fig.labels):
        fig.labels[:] = keep_labels
    for k, n in enumerate(keep_nodes):                    # judge maps nodes to labels by this number
        n["i"] = k
    return done, keep_nodes


def redecompose(fig):
    """decompose again, over the rule-free bitmap when the figure's rules were taken out (plain_decompose)"""
    if getattr(fig, "soft", False):
        # traced band by band over the bitmap as it is: its rules are part of it, soft edges and all (a rule put
        # back as a line of its core thickness lost the lighter rows along it)
        fig.decompose()
        return
    if getattr(fig, "clean", None) is None:
        fig.decompose()
        return
    orig = fig.img
    fig.img = fig.clean
    fig.lab = F.assign(fig.img, fig.cen)
    fig.decompose()
    fig.img = orig
    fig.lab = F.assign(orig, fig.cen)
    fig.prims = fig.prims + rule_prims(fig, fig.rules)


def _prim_box(p, cen):
    """bbox of a primitive (source pixels), through the element the emitter writes for it"""
    try:
        line = [ln for ln in body_from_fig(SimpleNamespace(prims=[p], cen=cen, name="", path="")) if ln.startswith("<")]
        return _shape_box(ET.fromstring(line[0])) if line else None
    except Exception:
        return None


def soften_outlines(fig, work, max_px=12.0):
    """the traced glyphs of small type come out heavier than the faint strokes of the JPEG source
    (every anti-aliased pixel goes to the type's colour).  The figure is rendered once, and in each
    window of an outlined small label the darkness of the drawing is scaled to that of the source by
    lightening the colours of the shapes that lie in it.  Returns the number of labels scaled."""
    # (labels of larger type too: the traced strokes of a bitmap's anti-aliased glyphs are usually fainter
    # than the glyphs, and are given back their weight by a stroke of their own colour - see body_from_fig)
    if getattr(fig, "soft", False):
        return 0            # traced band by band, the glyphs already carry the lightness of the source pixels
    idxs = [i for i, L in enumerate(fig.labels) if L.get("outline") and not L.get("sliver")]
    if not idxs:
        return 0
    svg = os.path.join(work, fig.name + "_pre.svg")
    emit_svg(fig, [], svg)
    ren = render_svg(svg, fig.W, fig.H)
    cen = [c.copy() for c in fig.cen]
    boxes = [_prim_box(p, fig.cen) for p in fig.prims]
    done = 0
    for i in idxs:
        L = fig.labels[i]
        tx0, ty0, tx1, ty1 = L["tight"]
        x0, y0 = int(max(0, math.floor(tx0 - 3))), int(max(0, math.floor(ty0 - 3)))
        x1, y1 = int(min(fig.W, math.ceil(tx1 + 3))), int(min(fig.H, math.ceil(ty1 + 3)))
        if x1 <= x0 or y1 <= y0:
            continue
        # only the glyph-sized shapes count and are recoloured: an arrow's shaft or a rule that crosses the
        # box of a slanted label is drawing, not type, and keeps its colour and weight
        fp = float(L.get("font_px") or 14.0)
        lim = max(24.0, 1.5 * fp)
        glyph = [(p_, b_) for p_, b_ in zip(fig.prims, boxes)
                 if b_ is not None and not (b_[0] >= x1 or b_[2] <= x0 or b_[1] >= y1 or b_[3] <= y0)
                 and max(b_[2] - b_[0], b_[3] - b_[1]) <= lim]
        if not glyph:
            continue
        mask = np.zeros((y1 - y0, x1 - x0), bool)
        for p_, b_ in glyph:
            gx0, gy0 = int(max(x0, math.floor(b_[0] - 2))), int(max(y0, math.floor(b_[1] - 2)))
            gx1, gy1 = int(min(x1, math.ceil(b_[2] + 2))), int(min(y1, math.ceil(b_[3] + 2)))
            mask[gy0 - y0:max(gy0 - y0 + 1, gy1 - y0), gx0 - x0:max(gx0 - x0 + 1, gx1 - x0)] = True
        ds = float(((255 - fig.img[y0:y1, x0:x1].min(axis=2)).astype(np.float64) * mask).sum())
        dr = float(((255 - ren[y0:y1, x0:x1].min(axis=2)).astype(np.float64) * mask).sum())
        if dr < 1.0:
            continue
        k = ds / dr
        if k < 1.08:
            if k > 0.95:
                continue
            k = min(1.0, k)
        else:
            # fainter than the original: a stroke of the shapes' own colour (a glyph stroke of unit width
            # gains twice its length in area) gives the glyphs back the darkness of the original
            L["thicken"] = round(min(0.8, (k - 1.0) / 2.0), 2)
            L["softened"] = round(k, 2)
            done += 1
            continue
        for p, b in glyph:
            c = np.asarray(cen[p["col"]], np.float32)          # cen: this pass's palette, prims already re-indexed by an earlier window
            p["col"] = _palette_index(cen, 255.0 - k * (255.0 - c), 6.0)
        L["softened"] = round(k, 2)
        done += 1
    if done:
        fig.cen = np.stack(cen).astype(np.float32)
        fig.lab = F.assign(fig.img, fig.cen)
    return done


def outline_labels(fig, nodes, ks, force=False):
    """labels whose reading cannot be settled become part of the drawing: their glyphs are no longer
    taken out of the colour layers (fig.T) and are traced as vector shapes, and no text stands for them.
    ks are label indices (as the verdict names them).  A label settled by hand (manual, vocab_read,
    vocab_fit, ruler) keeps its text; a sliver (a fragment of a glyph run narrower than a third of the
    type size) is simply dropped - its glyphs belong to a neighbouring label."""
    done = []
    for i in ks:
        if not (0 <= i < len(fig.labels)):
            continue
        L = fig.labels[i]
        # (a reading settled by hand, or a bit number of a ruler cell, keeps its text; a reading the machine
        # guessed - vocab_read, vocab_fit - is outlined like any other when its text cannot be matched)
        if not (force or L.get("force_outline")) and (L.get("manual") or L.get("ruler")):
            continue
        x0, y0, x1, y1 = [int(round(v)) for v in L.get("tight", (0, 0, 0, 0))]
        if x1 <= x0 or y1 <= y0:
            continue
        fp = L.get("font_px", 99.0)
        if min(x1 - x0, y1 - y0) < 0.3 * fp:
            L["outline"], L["sliver"] = True, True
            done.append(i)
            continue
        fig.T[max(0, y0 - 1):y1 + 1, max(0, x0 - 1):x1 + 1] = False
        L["outline"] = True
        done.append(i)
    return done


def outline_coverage(fig, ren, pad=2):
    """[(label index, share, ink px)] of every label traced as outlines (not a sliver of a neighbour): the
    share of the original's ink inside the label's box that the render shows.  The shape comparison leaves
    the boxes of the labels out, so this is what tells that the outlines were drawn at all.  The boxes of the
    lines of type kept as text are left out of the reckoning: there the text stands for the original's ink."""
    out = []
    srcd = (255 - fig.img.min(axis=2)).astype(np.float64)          # ink as darkness mass: anti-aliased strokes
    rend = (255 - ren.min(axis=2)).astype(np.float64)               # of a bitmap count by what they darken
    kept = np.zeros((fig.H, fig.W), bool)
    for L in fig.labels:
        if not L.get("outline") and not L.get("orphan") and L.get("tight") is not None:
            x0, y0, x1, y1 = (int(math.floor(v)) for v in L["tight"])
            kept[max(0, y0 - 2):y1 + 2, max(0, x0 - 2):x1 + 2] = True       # the box the label's masked pixels may reach to
    for i, L in enumerate(fig.labels):
        if not L.get("outline") or L.get("sliver"):
            continue
        x0, y0, x1, y1 = (int(math.floor(v)) for v in L["tight"])
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(fig.W, x1 + pad), min(fig.H, y1 + pad)
        win = ~kept[y0:y1, x0:x1]
        if not L.get("orphan"):
            win[:] = True
        a = float((srcd[y0:y1, x0:x1] * win).sum()) / 255.0
        share = float((rend[y0:y1, x0:x1] * win).sum()) / max(1.0, 255.0 * a)
        out.append((i, round(share, 2), int(a)))
    return out


def colour_suspects(fig, ren, min_px=150):
    """labels still drawn as text in whose window a large colour error lies (a reading set down where the
    original has other glyphs, a glyph of another colour): their drawing is not the original's."""
    wins, Twin = T.label_windows(fig)
    o = cv2.blur(fig.img.astype(np.float32), (5, 5))
    r = cv2.blur(ren.astype(np.float32), (5, 5))
    m = ((np.abs(o - r).max(axis=2) > T.COLOUR_ERR) & ~Twin).astype(np.uint8)
    n, cl, st, cen = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((5, 5), np.uint8)))
    out = []
    for k in range(1, n):
        if st[k, 4] < min_px:
            continue
        best, best_ov = None, 0
        for i, L in enumerate(fig.labels):
            if L.get("outline"):
                continue
            x0, y0, x1, y1 = wins[i]
            ov = max(0, min(x1, st[k, 0] + st[k, 2]) - max(x0, st[k, 0])) * max(0, min(y1, st[k, 1] + st[k, 3]) - max(y0, st[k, 1]))
            if ov > best_ov:
                best, best_ov = i, ov
        if best is not None and best_ov >= 0.25 * st[k, 2] * st[k, 3]:
            out.append(best)
    return sorted(set(out))


def reclaim_orphans(fig, nodes, ren, min_px=3):
    """Text pixels of the original that no label of the drawing accounts for any more (a fragment cut off a
    slanted line of type, a reading that was dropped as a duplicate): they are masked as text, so nothing
    draws them.  Where the render lacks them they are given back to the shapes, which trace them.
    Inside the box of a line of type kept as text, a stroke that runs right across the box (the arrow a
    slanted line of type sits on, which joins its glyphs into one piece) is given back as well."""
    cov = np.zeros((fig.H, fig.W), bool)
    for n in nodes:
        i = n.get("i")
        if i is None or not (0 <= i < len(fig.labels)) or fig.labels[i].get("outline"):
            continue
        x0, y0, x1, y1 = (int(math.floor(v)) for v in fig.labels[i]["tight"])
        cov[max(0, y0 - 2):y1 + 2, max(0, x0 - 2):x1 + 2] = True
    if not fig.T.any():
        return 0
    src = (fig.lab >= 0) & (fig.img.min(axis=2) < T.INK_MAX)
    # drawn, to the eye, means as dark as the pixel of the original: a pale zone of the background may close
    # over the place of a masked glyph (its hole is traced away), and such a wash must not pass for the glyph
    ds = (255 - fig.img.min(axis=2)).astype(np.int16)
    dr = (255 - ren.min(axis=2)).astype(np.int16)
    got = cv2.dilate(dr, np.ones((3, 3), np.uint8)) >= np.maximum(24, (0.6 * ds).astype(np.int16))
    got5 = cv2.dilate(dr, np.ones((5, 5), np.uint8)) >= np.maximum(24, (0.6 * ds).astype(np.int16))
    orph = (fig.T & src & ~got & ~cov).astype(np.uint8)
    # the rest of the released glyphs too (the pixels the tolerance counts as drawn): all the masked ink
    # that joins them, short of the labels that are drawn as text
    for _ in range(4):
        orph = (orph | (cv2.dilate(orph, np.ones((3, 3), np.uint8)) & fig.T & ~cov).astype(np.uint8)).astype(np.uint8)
    orph = orph & (fig.T & ~cov).astype(np.uint8)
    # strokes crossing the box of a kept line of type (they join its glyphs in the original)
    cross = (fig.T & src & cov & ~got5).astype(np.uint8)
    n, cc, st, _ = cv2.connectedComponentsWithStats(cross, connectivity=8)
    for k in range(1, n):
        w, h, a_ = int(st[k, 2]), int(st[k, 3]), int(st[k, 4])
        if a_ < 6 or min(w, h) > 6:
            continue
        cx, cy = st[k, 0] + w / 2.0, st[k, 1] + h / 2.0
        for n_ in nodes:
            i = n_.get("i")
            if i is None or not (0 <= i < len(fig.labels)) or fig.labels[i].get("outline"):
                continue
            x0, y0, x1, y1 = (int(math.floor(v)) for v in fig.labels[i]["tight"])
            if x0 <= cx <= x1 and y0 <= cy <= y1 and (x1 - x0) >= 20 and (y1 - y0) >= 8 \
                    and (w >= 0.7 * (x1 - x0) or h >= 0.7 * (y1 - y0)):
                orph[cc == k] = 1
                break
    n, cc, st, _ = cv2.connectedComponentsWithStats(orph, connectivity=8)
    ks = [k for k in range(1, n) if st[k, 4] >= min_px]
    for k in ks:
        fig.T[cc == k] = False
    if not ks:
        return []
    # one box per group of the released pieces (pieces within 5 px of each other): the box is entered as a
    # label traced as outlines, so the shape comparison leaves it out and the outline check judges it instead
    m = np.isin(cc, ks).astype(np.uint8)
    n2, cc2, st2, _ = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((5, 5), np.uint8)), connectivity=8)
    return [(int(st2[k, 0]), int(st2[k, 1]), int(st2[k, 0] + st2[k, 2]), int(st2[k, 1] + st2[k, 3])) for k in range(1, n2) if st2[k, 4] >= min_px]


def dedupe_labels(fig, overlap=0.7):
    """one line of type found twice: the first OCR pass boxes a slanted line loosely, the slanted pass and
    the re-reads box it again, each with a reading of its own -- the line would be set twice, or set once and
    traced once more over it.  Of two labels whose boxes cover each other (the smaller lies mostly in the
    larger), the larger gives way when it merely contains the smaller; otherwise the label whose box is the
    tighter about the ink in the frame of its own angle stays.  Returns [(dropped label, its text)]."""
    L = list(fig.labels)
    val = (255 - fig.img.min(axis=2)).astype(np.float32)

    def dens(a):
        x0, y0, x1, y1 = a["tight"]
        X0, Y0 = int(max(0, x0 - 4)), int(max(0, y0 - 4))
        X1, Y1 = int(min(fig.W, x1 + 4)), int(min(fig.H, y1 + 4))
        if X1 - X0 < 2 or Y1 - Y0 < 2:
            return 0.0
        sub = val[Y0:Y1, X0:X1]
        best = 0.0
        angs = (0.0,) if abs(a.get("rot") or 0.0) < 0.5 else (abs(a["rot"]), -abs(a["rot"]))
        for ang in angs:                       # the tighter of the two senses of the angle (the sign convention differs)
            fr = sub if not ang else cv2.warpAffine(sub, cv2.getRotationMatrix2D(((X1 - X0) / 2.0, (Y1 - Y0) / 2.0), ang, 1.0),
                                                    (X1 - X0, Y1 - Y0), flags=cv2.INTER_LINEAR, borderValue=0.0)
            ink = fr > 40
            if ink.any():
                ys, xs = np.nonzero(ink)
                best = max(best, float(ink.sum()) / float((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)))
        return best

    def plausible(a):                           # can the box hold what it is said to read? (a line of n glyphs is
        w, h = a["tight"][2] - a["tight"][0], a["tight"][3] - a["tight"][1]     # at least 0.3 n heights long)
        n = sum(1 for ch in str(a.get("text", "")) if not ch.isspace())
        return n <= 2 or w >= 0.3 * h * n
    pl = [plausible(a) for a in L]
    drop = {}
    for i in range(len(L)):
        for j in range(i + 1, len(L)):
            if i in drop or j in drop:
                continue
            a, b = L[i]["tight"], L[j]["tight"]
            inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
            ai, aj = (a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])
            small = min(ai, aj)
            if inter < overlap * small:
                continue
            if pl[i] != pl[j]:
                k = j if not pl[j] else i                    # a box too small for what it is said to read is a piece
                if inter < 0.5 * (aj if not pl[j] else ai):   # of the other's line of type, not a label of its own
                    continue
            elif inter >= 0.9 * small and max(ai, aj) >= 1.5 * small:
                k = i if ai > aj else j                      # the larger box merely holds the smaller: the line of type wins
            else:
                di, dj = dens(L[i]), dens(L[j])
                k = i if di > dj + 1e-6 else j               # equal: the later one
            drop[k] = L[k].get("text", "")
    if drop:
        fig.labels = [q for q in L if q is not None and id(q) not in {id(L[k]) for k in drop}]
        return [(k, t) for k, t in sorted(drop.items())]
    return []


def rebox_fragments(fig):
    """a label whose glyphs fill only a corner of what its reading needs - the box the OCR gave holds far more
    type than was read, or far fewer glyphs than the reading takes were found in it (two letters of a word of
    light type over a dark ground) - is a fragment of a line of type: whatever it was spelled as, it is traced."""
    out = []
    for i, L in enumerate(fig.labels):
        if L.get("outline") or L.get("orphan") or L.get("manual") or isinstance(L.get("rot"), float):
            continue
        chars = [c for c in unicodedata.normalize("NFKC", L.get("text") or "") if c.isalnum()]
        n = max(1, len(chars))
        x0, y0, x1, y1 = L["tight"]
        h = max(1.0, float(y1 - y0))
        ob = L.get("obox") or L["tight"]
        wide = max(float(x1 - x0), float(ob[2] - ob[0]))
        # the width n characters of this height take: a CJK character a full em, a Latin one about half
        need = sum((1.0 if ord(c) > 0x2E7F else 0.55) * h for c in chars)
        more = wide > 1.6 * need and n <= 4                   # the OCR box holds well over twice the reading
        fewer = float(x1 - x0) < 0.6 * need                   # the glyphs found cover too little for the reading
        part = (float(ob[2] - ob[0]) > 1.35 * float(x1 - x0) + 4.0 and wide > 1.1 * need)   # ... and they fill only part of its box
        if more or fewer or part:
            L["force_outline"] = True
            out.append((i, L.get("text")))
    return out


def holds(L):
    """the box can hold what the label is said to read (a line of n glyphs is at least 0.3 letter heights wide
    for each of them)"""
    n = sum(1 for ch in str(L.get("text", "")) if not ch.isspace())
    w, h = L["tight"][2] - L["tight"][0], L["tight"][3] - L["tight"][1]
    rot = L.get("rot")
    if isinstance(rot, float) and abs(rot) > 20.0:       # a steep line of type: its box is as tall as it is long
        gm = L.get("gmask") or []
        gh = float(sorted(g[3] for g in gm)[len(gm) // 2]) if gm else 14.0
        return math.hypot(w, h) >= 0.3 * gh * n
    return n <= 2 or w >= 0.3 * h * n


def slant_recover(fig, verbose=True):
    """lines of type set along slanted lines, which the OCR had cut into pieces or taken for one big upright
    block: the glyphs are joined along their lines (Fig.slant_pass), the line with most glyphs first; a label
    whose glyphs lie for the most part on such a line gives way to it."""
    if fig.name in SCRIPTS or not fig.labels:
        return []
    res = fig.slant_pass()
    if not res or not res[0]:
        return []
    infos, mask = res
    H, W = fig.T.shape
    drop, found = [], []
    for i, L in enumerate(fig.labels):
        if L.get("outline"):
            continue
        x0, y0, x1, y1 = (int(round(v)) for v in L["tight"])
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        if x1 <= x0 or y1 <= y0:
            continue
        own = int(fig.T[y0:y1, x0:x1].sum())
        if own < 6:                                  # a sliver of a box without a glyph of its own: a phantom of the OCR
            drop.append(i)
            continue
        on = int(cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8))[y0:y1, x0:x1].sum())   # as broad as the mask of the type
        if on and on >= 0.6 * max(1, own):
            drop.append(i)
    found = [(i, fig.labels[i]["text"]) for i in drop]
    fig.labels = [L for i, L in enumerate(fig.labels) if i not in set(drop)] + list(infos)
    fig.T |= mask
    if verbose:
        print("  lines of type set along slanted lines, found from their glyphs: %d (%d loose labels gave way: %s)" % (len(infos), len(drop), found))
        for l in infos:
            print("     %6.1f deg  %r  at %s" % (l["rot"], l["text"], [int(round(v)) for v in l["tight"]]))
    return found


def build_svg(fig, work, nodes=None, body=None, do_text=True, verbose=True):
    """complete pipeline: probe -> nodes -> SVG -> Chrome render -> compare.  Like tikzbuild.build_fig with
    Chrome instead of xelatex; the labels stand where their calibrated centres are, their baselines from the
    glyph outlines of the fonts that draw them (as XeTeX places a node with anchor=center).  Nodes and body
    may be given (a figure whose text is already settled, e.g. read from its TikZ version)."""
    os.makedirs(work, exist_ok=True)
    fresh = (body is None and (nodes is None or bool(getattr(fig, "outlined", False)) or bool(getattr(fig, "ruled", False))
                                or getattr(fig, "orphan_rounds", 0) > 0 or bool(getattr(fig, "labels_pending", False))))
    if nodes is None:
        dup = [] if fig.name in SCRIPTS else dedupe_labels(fig)
        if verbose and dup:
            print("  lines of type found twice; the looser box of each is dropped:", dup)
        if do_text:
            slant_recover(fig, verbose=verbose)
            frag = rebox_fragments(fig)
            if verbose and frag:
                print("  fragments of lines of type (their box does not match their reading), traced:", frag)
        nodes = T.calibrate_text(fig, work) if (do_text and fig.labels) else []
        if fig.name in SCRIPTS:
            set_script_type(fig, nodes)
        auto = [n for n in nodes if not fig.labels[n["i"]].get("manual")]       # a reading settled by hand is not re-spelled
        fig.text_changes = T.final_text(fig, auto, work) if (T.SPELL_FIX and auto) else []
        reread = vocab_relabel(fig, auto, work) + vocab_fit(fig, auto, work)
        tiny = settle_tiny(fig, auto)
        if tiny:
            reread = reread + [(i, a, b) for i, a, b in tiny]
        if reread:
            fig.text_changes = list(fig.text_changes) + reread
            if verbose:
                print("  re-read against the document's words:", reread)
    _holds = holds
    odd = [i for i, L in enumerate(fig.labels) if not L.get("outline") and len(L.get("text", "")) > 1
           and (L["tight"][2] - L["tight"][0] < 8 or L["tight"][3] - L["tight"][1] < 6 or not _holds(L))]
    for i in odd:                                      # a box of a few pixels for a line of type: its glyphs were lost
        fig.labels[i]["force_outline"] = True
    manual, nodes = apply_text_fix(fig, nodes)
    for n in nodes:                                    # readings listed in OUTLINE: traced, whatever evidence an OCR gives
        i = n.get("i")
        if n["text"] in OUTLINE.get(fig.name, ()) and i is not None and 0 <= i < len(fig.labels):
            fig.labels[i]["force_outline"] = True
    if verbose and manual:
        print("  pixel-verified text:", manual)
    svg = os.path.join(work, fig.name + ".svg")
    emit_svg(fig, nodes, svg, body=body)
    ren = render_svg(svg, fig.W, fig.H)
    settle_boxes(fig, ren, nodes, verbose=verbose and False)
    fig.render = ren
    pymupdf.Pixmap(pymupdf.csRGB, ren.shape[1], ren.shape[0], ren.tobytes(), False).save(os.path.join(work, fig.name + "_render.png"))
    rep = T.compare(fig, ren)
    rep["outline_cov"] = outline_coverage(fig, ren)
    rep["gaps"] = near_label_gaps(fig, ren)
    if getattr(fig, "soft", False):
        rep["soft"] = True                           # the drawing is traced band by band, not made of strokes
    if verbose and rep["gaps"]:
        print("  ink near labels: missing/excess px", [(fig.labels[i]["text"], a, b) for i, a, b in rep["gaps"]])
    json.dump(nodes, open(os.path.join(work, fig.name + "_nodes.json"), "w"), ensure_ascii=False)
    rep = T.judge(fig, nodes, rep, work)
    json.dump(rep, open(os.path.join(work, fig.name + "_rep.json"), "w"), ensure_ascii=False, default=str)
    json.dump(fig.labels, open(os.path.join(work, fig.name + "_labels.json"), "w"), ensure_ascii=False, default=str)
    json.dump([[round(float(v), 2) for v in c] for c in fig.cen], open(os.path.join(work, fig.name + "_cen.json"), "w"))
    T.verdict(fig, rep)                               # sets rep["bad"]
    if (fresh and not getattr(fig, "soft", False)
            and not (getattr(fig, "rules", None) and not getattr(fig, "ruled", False))
            and not os.environ.get("SVGBUILD_NO_SOFT") and rep.get("bad")
            and any(str(b).startswith(("shape", "fill", "colour")) for b in rep["bad"])):
        # the drawing is not made up of strokes faithfully (shape, a fill, or a colour region): before any line
        # of type is given up, the drawing is traced band by band of darkness, pixel for pixel as the original;
        # the labels are then judged on their own merits
        if verbose:
            print("  the drawing is not made up faithfully of strokes: every colour layer is traced band by band of darkness")
        fig.soft = True
        fig.prims = []
        fig.labels_pending = True                      # the labels are judged again on the traced drawing
        redecompose(fig)
        return build_svg(fig, work, nodes=nodes, verbose=verbose)
    if fresh and (not getattr(fig, "rules", None) or getattr(fig, "ruled", False)) \
            and not os.environ.get("SVGBUILD_NO_OUTLINE") \
            and getattr(fig, "outline_rounds", 0) < 6:
        bad = []
        for b in rep["bad"]:
            if str(b).startswith("label"):
                k = int(str(b).split()[1].split("(")[0])
                if k < len(fig.labels) and not fig.labels[k].get("outline"):
                    bad.append(k)
        if "colour" in rep["bad"] and fig.render is not None:
            bad += [k for k in colour_suspects(fig, fig.render) if k not in bad]
        if not bad and rep["bad"] and not all(str(b).startswith(("shape", "fill")) for b in rep["bad"]) \
                and getattr(fig, "outline_rounds", 0) >= 2 and any(not L.get("outline") for L in fig.labels):
            # labels that pass one by one but do not make up the original together: the last resort is to trace
            # every line of type of the figure as outlines (faithful to the pixels, no reading claimed)
            bad = [i for i, L in enumerate(fig.labels) if not L.get("outline")]
            fig.trace_all = True
            if verbose:
                print("  the labels do not make up the original together: all type is traced as outlines")
        if verbose and (rep["bad"] or bad):
            print("  outline round %d: bad %s -> outlining %s" % (getattr(fig, "outline_rounds", 0) + 1, rep["bad"], bad))
        # a label to be traced that lies over a line of type kept as text is the same line read otherwise
        # (the OCR gave the word twice): nothing is traced for it, the kept text stands for both
        def _bx(q):
            a_ = q.get("tight", (0, 0, 0, 0))
            return (min(a_[0], a_[2]), min(a_[1], a_[3]), max(a_[0], a_[2]), max(a_[1], a_[3]))
        if fig.name in TRACE_ALL and any(not L.get("outline") for L in fig.labels):
            # all type of the figure is traced; a line the OCR gave twice is traced once
            bad, kept = [], []
            for i, L in enumerate(fig.labels):
                if L.get("outline"):
                    continue
                bx_ = _bx(L)
                twice = False
                for kb in kept:
                    inter = max(0.0, min(bx_[2], kb[2]) - max(bx_[0], kb[0])) * max(0.0, min(bx_[3], kb[3]) - max(bx_[1], kb[1]))
                    if inter >= 0.7 * max(1.0, min((bx_[2] - bx_[0]) * (bx_[3] - bx_[1]), (kb[2] - kb[0]) * (kb[3] - kb[1]))):
                        twice = True
                        break
                if twice:
                    L.update(outline=True, same_as=True)
                else:
                    kept.append(bx_)
                    bad.append(i)
            fig.trace_all = True
            if verbose:
                print("  the type of this figure is not attributed to its boxes line by line: all of it is traced as outlines")
        for k in list(bad):
            if not (0 <= k < len(fig.labels)) or fig.labels[k].get("orphan"):
                continue
            ax0, ay0, ax1, ay1 = _bx(fig.labels[k])
            for j, M in enumerate(fig.labels):
                if j == k or j in bad or M.get("outline") or M.get("orphan") or M.get("tight") is None:
                    continue
                bx0, by0, bx1, by1 = _bx(M)
                inter = max(0.0, min(ax1, bx1) - max(ax0, bx0)) * max(0.0, min(ay1, by1) - max(ay0, by0))
                if inter >= 0.7 * max(1.0, min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0))):
                    fig.labels[k].update(outline=True, same_as=j)
                    bad.remove(k)
                    if verbose:
                        print("  label %d lies under the kept text of label %d: not traced twice" % (k, j))
                    break
        done = outline_labels(fig, nodes, bad, force=bool(getattr(fig, "trace_all", False)))
        if done:
            if verbose:
                print("  labels whose reading cannot be settled are traced as outlines:",
                      [(i, fig.labels[i]["text"], [round(v) for v in fig.labels[i]["tight"]]) for i in done])
            fig.text_changes = list(getattr(fig, "text_changes", [])) + [(-1, fig.labels[i]["text"], "<outline>", []) for i in done]
            keep = [n for n in nodes if n.get("i") not in set(done)]
            fig.prims = []
            redecompose(fig)
            recolor_fills(fig)
            tint_fills(fig)
            nsoft = soften_outlines(fig, work)
            if verbose and nsoft:
                print("  outlines of small type lightened to the faintness of the source:", nsoft)
            fig.outlined = True
            fig.outline_rounds = getattr(fig, "outline_rounds", 0) + 1
            return build_svg(fig, work, nodes=keep, verbose=verbose)
    if fresh and not os.environ.get("SVGBUILD_NO_OUTLINE") and getattr(fig, "orphan_rounds", 0) < 3 and fig.render is not None:
        orphans = reclaim_orphans(fig, nodes, fig.render)
        if orphans:
            if verbose:
                print("  masked text pixels that no label accounts for are traced as shapes: %d groups %s" % (len(orphans), orphans[:6]))
            cen = np.asarray(fig.cen, np.float64)
            col = cen[int(np.argmin(cen.sum(axis=1)))] if len(cen) else np.zeros(3)
            for (gx0, gy0, gx1, gy1) in orphans:
                fig.labels.append(dict(text="", tight=(float(gx0), float(gy0), float(gx1), float(gy1)), outline=True, orphan=True,
                                       col=np.asarray(col, np.float64).copy(), bgc=np.full(3, 255.0, np.float32), evidence=[], nglyph=0))
            fig.orphan_rounds = getattr(fig, "orphan_rounds", 0) + 1
            if os.environ.get("SVGBUILD_DUMP"):
                cv2.imwrite(os.path.join(work, fig.name + "_T.png"), fig.T.astype(np.uint8) * 255)
                cv2.imwrite(os.path.join(work, fig.name + "_lab.png"), ((fig.lab + 1) * 255 // (len(fig.cen) + 1)).astype(np.uint8))
            fig.prims = []
            redecompose(fig)
            recolor_fills(fig)
            tint_fills(fig)
            return build_svg(fig, work, nodes=nodes, verbose=verbose)
    if fresh and not getattr(fig, "soft", False) and not getattr(fig, "rules", None) \
            and not os.environ.get("SVGBUILD_NO_SOFT") and rep.get("bad") \
            and any(str(b).startswith(("shape", "fill", "outline")) for b in rep["bad"]):
        # the strokes, heads and shapes of the generic reading do not make up the original faithfully enough,
        # or the traced outlines of its type came out incomplete: every colour layer is then traced exactly,
        # band by band of darkness, and the type stands as it was settled above (text, or traced outlines)
        if verbose:
            print("  the drawing is not made up faithfully of strokes: every colour layer is traced band by band of darkness")
        fig.soft = True
        fig.prims = []
        if any(not str(b).startswith(("shape", "fill", "outline")) for b in rep["bad"]):
            fig.outlined = True          # type still unsettled gets its rounds as outlines in the traced drawing
        redecompose(fig)
        return build_svg(fig, work, nodes=nodes, verbose=verbose)
    if verbose:
        T.report(fig, nodes, rep)
        T.report_text_changes(fig, getattr(fig, "text_changes", []))
    return nodes, rep


RULE_MINLEN = 36          # px: a straight dark run at least this long is a rule, not a glyph stroke
REGISTER_RULES = 12       # a bitmap with at least this many rules is a ruled register figure
LINE_GAP = 5              # px: an empty run of rows / columns this long separates two lines of type
REGISTER_FAMILY = ["Avenir Next"]      # the sans of these bitmaps (Chrome embeds it as a TrueType subset)


def long_rules(img, thr=140, minlen=RULE_MINLEN):
    """straight dark rules of a bitmap: [(horiz, x0, y0, x1, y1)] with y1/x1 exclusive, plus their mask"""
    dark = (img.max(axis=2) < thr).astype(np.uint8)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (minlen, 1))
    hor = cv2.dilate(cv2.erode(dark, k), k)
    k2 = cv2.getStructuringElement(cv2.MORPH_RECT, (1, minlen))
    ver = cv2.dilate(cv2.erode(dark, k2), k2)
    rules = []
    for m, horiz in ((hor, True), (ver, False)):
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if (horiz and h > 8) or (not horiz and w > 8):
                continue                                   # a solid block, not a rule
            rules.append((horiz, x, y, x + w, y + h))
    return rules, (hor | ver).astype(bool)


def rule_prims(fig, rules):
    """the rules as stroke primitives: centre and effective width from the darkness profile across the rule"""
    img = fig.img.astype(np.float32).mean(axis=2)
    out = []
    for horiz, x0, y0, x1, y1 in rules:
        lo, hi = (y0, y1) if horiz else (x0, x1)
        a0, a1 = (x0, x1) if horiz else (y0, y1)
        if a1 - a0 < 24:
            continue
        mid = img[:, a0 + 10:a1 - 10] if horiz else img[a0 + 10:a1 - 10, :]
        prof = mid.mean(axis=1) if horiz else mid.mean(axis=0)       # intensity across the rule
        bgv = float(np.median(np.concatenate([prof[max(0, lo - 5):max(1, lo - 2)], prof[hi + 2:hi + 5]])))
        core = float(prof[lo:hi].min())
        if bgv - core < 60:
            continue                                                   # too faint to be a rule
        cov = np.clip((bgv - prof) / (bgv - core), 0, 1)
        sel = slice(max(0, lo - 3), hi + 3)
        c = cov[sel]
        idx = np.arange(sel.start, sel.start + len(c), dtype=np.float64) + 0.5
        centre = float((c * idx).sum() / max(1e-6, c.sum()))
        width = float(c.sum())
        box = fig.img[max(0, lo - 2):hi + 2, a0 + 10:max(a0 + 11, a1 - 10)] if horiz else \
            fig.img[a0 + 10:max(a0 + 11, a1 - 10), max(0, lo - 2):hi + 2]
        dark = box.reshape(-1, 3)[box.mean(axis=2).reshape(-1) <= core + 40]
        colr = dark.mean(axis=0) if len(dark) >= 8 else np.zeros(3)   # the ink of the rule itself
        out.append(dict(kind="stroke", horiz=horiz, a=float(a0), b=float(a1), c=centre, w=width, col=fig.nearest_col(colr)))
    return out


def strip_rules(fig, work_root=WORK):
    """ruled bitmaps (register field diagrams): the long rules are taken out of the bitmap and put back as
    exact line primitives.  Left in, the JPEG halo around a rule welds the glyphs next to it into one label
    (a ruler digit plus its tick marks: a 65x44 "label" set in 74 px type), and the label window opened
    over it then hides the rule from every check.  Leaves fig.clean (the rule-free bitmap) and fig.rules;
    the original bitmap and its palette labels are restored.  Returns the number of rules taken out."""
    rules, mask = long_rules(fig.img)
    if len(rules) < 4:
        return 0
    clean = cv2.inpaint(fig.img[..., ::-1], cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8)), 3, cv2.INPAINT_TELEA)[..., ::-1]
    os.makedirs(work_root, exist_ok=True)
    tmp = os.path.join(work_root, fig.name + "_clean.png")
    cv2.imwrite(tmp, cv2.cvtColor(clean, cv2.COLOR_RGB2BGR))
    fig.clean, fig.rules = np.ascontiguousarray(clean), rules
    return len(rules)


def _annex_orphans(fig, L, work):
    """glyphs on the label's own line that the OCR left out (MATT read as MA, the TT left to the shapes): the strip
    beside the label is read again; when the reading carries the old text on, the label grows over the glyphs.
    Returns (tight, text) or None."""
    x0, y0, x1, y1 = (int(round(v)) for v in L["tight"])
    h = y1 - y0
    if h < 8 or L.get("rot"):
        return None
    os.makedirs(work, exist_ok=True)
    best = None
    for side in (1, -1):
        sx0, sx1 = (x1, int(min(fig.W, x1 + 1.6 * h))) if side > 0 else (int(max(0, x0 - 1.6 * h)), x0)
        if sx1 - sx0 < 4:
            continue
        ry0, ry1 = max(0, y0 - 2), min(fig.H, y1 + 2)
        dist = np.sqrt(((fig.img[ry0:ry1, sx0:sx1].astype(np.float32) - L["bgc"]) ** 2).sum(axis=2))
        I = (dist > 70).astype(np.uint8)
        I &= ~fig.T[ry0:ry1, sx0:sx1]                      # another label's type is not an orphan
        n, cc, st, _ = cv2.connectedComponentsWithStats(I, connectivity=8)
        comps = sorted([(int(x) + sx0, int(y) + ry0, int(w), int(hh), int(a))
                        for ci, (x, y, w, hh, a) in enumerate(st) if ci and a >= 6], key=lambda c: c[0])
        if not comps:
            continue
        keep, edge, gap = [], (x1 if side > 0 else x0), max(3, 0.5 * h)
        for c in (comps if side > 0 else comps[::-1]):
            near = c[0] if side > 0 else c[0] + c[2]
            if abs(near - edge) > gap or not (0.45 * h <= c[3] <= 1.3 * h) or c[2] > 3.5 * h or c[1] + c[3] <= y0 + 2 or c[1] >= y1 - 2:
                break
            keep.append(c)
            edge = c[0] + c[2] if side > 0 else c[0]
            gap = max(3, 0.45 * h)
        if not keep:
            continue
        tx0 = min(x0, min(c[0] for c in keep))
        tx1 = max(x1, max(c[0] + c[2] for c in keep))
        ty0, ty1 = min(y0, min(c[1] for c in keep)), max(y1, max(c[1] + c[3] for c in keep))
        crop = fig.img[max(0, ty0 - 4):ty1 + 4, max(0, tx0 - 4):tx1 + 4]
        r = _read(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4), work, "%s_annex_%d_%d" % (fig.name, ty0, tx0))
        old = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]", "", L["text"]).lower()
        for text, conf in r[:2]:
            new = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]", "", text).lower()
            if old and (new == old or new.startswith(old) or new.endswith(old)) and (tx1 - tx0) > (x1 - x0) * 1.15:
                got = ((tx0, ty0, tx1, ty1), text.strip())
                if best is None or (got[0][2] - got[0][0]) > (best[0][2] - best[0][0]):
                    best = got
    return best


def tidy_labels(fig, work=WORK):
    """labels that hold two lines of type are cut into one label per line (each line read by the OCR), and
    a rule running on from a word (EID---) is handed back to the shapes.  Returns the number of labels
    changed.  Runs after text_glyphs and before decompose, so both see the cut."""
    os.makedirs(work, exist_ok=True)
    out, changed = [], 0
    if fig.name in SCRIPTS:                                   # every item is a line of its own already
        return 0
    cuts = LABEL_CUT.get(fig.name, [])
    for (cx0, cy0, cx1, cy1) in cuts:                 # an arrow head and the like welded into a label: a shape
        fig.T[max(0, cy0):cy1, max(0, cx0):cx1] = False
    for L in [L for L in fig.labels if L["text"] in DROP_LABELS.get(fig.name, ())]:   # a box without any text
        x0, y0, x1, y1 = (int(v) for v in L["tight"])
        fig.T[max(0, y0 - 2):y1 + 3, max(0, x0 - 2):x1 + 3] = False      # its rule and arrow are graphics
        fig.labels.remove(L)
    for L in fig.labels:
        x0, y0, x1, y1 = (int(round(v)) for v in L["tight"])
        if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", L["text"]):
            fig.T[max(0, y0 - 4):y1 + 4, max(0, x0 - 4):x1 + 4] = False     # a lone marker (an arrow, a bullet): a shape
            changed += 1
            continue
        if L.get("rot"):
            out.append(L)
            continue
        grown = _annex_orphans(fig, L, work)
        if grown:
            (x0, y0, x1, y1), text = grown
            ax0, ay0, ax1, ay1 = int(max(0, x0 - 2)), int(max(0, y0 - 2)), int(min(fig.W, x1 + 2)), int(min(fig.H, y1 + 2))
            dist = np.sqrt(((fig.img[ay0:ay1, ax0:ax1].astype(np.float32) - L["bgc"]) ** 2).sum(axis=2))
            fig.T[ay0:ay1, ax0:ax1] |= dist > 70
            L = dict(L, text=text, conf=min(L["conf"], 0.5), tight=(float(x0), float(y0), float(x1), float(y1)),
                     obox=(float(x0), float(y0), float(x1), float(y1)), annexed=True)
            changed += 1
        wx0, wy0 = int(max(0, x0 - 4)), int(max(0, y0 - 4))
        wx1, wy1 = int(min(fig.W - 1, x1 + 4)), int(min(fig.H - 1, y1 + 4))
        R = (slice(wy0, wy1 + 1), slice(wx0, wx1 + 1))
        dist = np.sqrt(((fig.img[R].astype(np.float32) - L["bgc"]) ** 2).sum(axis=2))
        I = (dist > 70).astype(np.uint8)
        hit = False
        for (cx0, cy0, cx1, cy1) in cuts:
            ax0, ay0, ax1, ay1 = max(cx0, wx0), max(cy0, wy0), min(cx1, wx1 + 1), min(cy1, wy1 + 1)
            if ax0 < ax1 and ay0 < ay1:
                I[ay0 - wy0:ay1 - wy0, ax0 - wx0:ax1 - wx0] = 0
                hit = True
        n, cc, st, _ = cv2.connectedComponentsWithStats(I, connectivity=8)
        comps = [(int(x) + wx0, int(y) + wy0, int(w), int(h), int(a), ci)
                 for ci, (x, y, w, h, a) in enumerate(st) if ci and a >= 4]
        if len(comps) < 2:
            out.append(L)
            continue
        hs = [c[3] for c in comps if c[2] >= 3 and c[3] >= 8]
        mh = float(max(set(hs), key=lambda h: sum(1 for v in hs if abs(v - h) <= max(2, 0.1 * h)))) if hs else 0.0   # the usual glyph height
        rules = [c for c in comps
                 if (mh and (c[3] > 2.0 * mh or (c[2] >= 1.6 * mh and c[3] <= 0.6 * mh and c[2] >= 40)))   # a blob, an arrow
                 or (c[2] >= 50 and c[3] <= 6) or (c[3] >= 50 and c[2] <= 6)
                 or (c[1] == wy0 and c[1] + c[3] == wy1 + 1 and c[2] <= 6)       # a rule crossing the label
                 or (c[0] == wx0 and c[0] + c[2] == wx1 + 1 and c[3] <= 6)
                 or (c[3] <= 3 and c[2] >= 15 and (c[0] == wx0 or c[0] + c[2] == wx1 + 1))]   # an arrow shaft entering the label
        rest = [c for c in comps if c not in rules]
        if rules and not rest:
            out.append(L)
            continue
        if rules or hit:                                  # the label is cut back to its glyphs
            if rules:
                keep = np.ones(n, bool)
                for c in rules:
                    keep[c[5]] = False
                fig.T[R] &= keep[cc]
            L = dict(L, tight=_bbox(rest), ink=int(sum(c[4] for c in rest)), nglyph=len([c for c in rest if c[3] >= 6]))
            changed += 1
        glyphs = [c for c in rest if c[3] >= 6]
        if not glyphs:
            out.append(L)
            continue
        tall = (y1 - y0) >= 1.6 * float(np.median([c[3] for c in glyphs]))
        if not tall:
            out.append(L)
            continue
        rows = np.zeros((wy1 - wy0 + 1, wx1 - wx0 + 1), bool)
        for c in rest:
            rows[c[1] - wy0:c[1] - wy0 + c[3], c[0] - wx0:c[0] - wx0 + c[2]] |= cc[c[1] - wy0:c[1] - wy0 + c[3], c[0] - wx0:c[0] - wx0 + c[2]] == c[5]
        spans = _spans(rows.any(axis=1), 3)
        groups = []
        for a, b in spans:
            inside = [c for c in rest if a <= (c[1] - wy0) + c[3] / 2.0 < b]
            if inside:
                groups.append(inside)
        wmax = max(max(c[0] + c[2] for c in g) - min(c[0] for c in g) for g in groups)
        good = [g for g in groups if sum(c[4] for c in g) >= 12 and max(c[1] + c[3] for c in g) - min(c[1] for c in g) >= 8
                and max(c[0] + c[2] for c in g) - min(c[0] for c in g) >= 0.2 * wmax]
        if len(good) < 2:
            out.append(L)
            continue
        # small rows (a dot, an accent) go with the nearest line
        for g in groups:
            if g in good:
                continue
            cy = sum(c[1] + c[3] / 2.0 for c in g) / len(g)
            near = min(good, key=lambda h: abs(sum(c[1] + c[3] / 2.0 for c in h) / len(h) - cy))
            near.extend(g)
        parts = []
        for g in good:
            gx0, gy0, gx1, gy1 = _bbox(g)
            crop = fig.img[max(0, gy0 - 4):gy1 + 4, max(0, gx0 - 4):gx1 + 4]
            r = _read(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4), work, "%s_%d_%d" % (fig.name, gy0, gx0))
            text = r[0][0] if len(r) == 1 and r[0][0] else L["text"]
            conf = r[0][1] if len(r) == 1 and r[0][0] else 0.0
            parts.append((g, text, conf))
        real = [p for p in parts if re.search(r"[A-Za-z0-9\u4e00-\u9fff]", p[1])]
        if not real:                                       # lone markers (arrows, bullets): shapes, not type
            out.append(L)
            continue
        # the cut lines are read worse than the whole label was (one line of type cut into letter fragments): keep it
        if len(real) == len(parts) and L["conf"] >= 0.5 and sum(p[2] for p in parts) / len(parts) < L["conf"] - 0.15:
            out.append(L)
            continue
        fig.T[R] = False
        for g, text, conf in real:
            gx0, gy0, gx1, gy1 = _bbox(g)
            keep = np.zeros(n, bool)
            for c in g:
                keep[c[5]] = True
            fig.T[R] |= keep[cc]
            out.append(dict(L, text=text, conf=min(L["conf"], 0.5), tight=(float(gx0), float(gy0), float(gx1), float(gy1)),
                            obox=(float(gx0), float(gy0), float(gx1), float(gy1)), ink=int(sum(c[4] for c in g)),
                            nglyph=max(1, sum(1 for c in g if c[3] >= 6 and c[2] >= 2)), alt="", split=True))
        changed += 1
    fig.labels = out
    return changed


def _bbox(comps):
    return (min(c[0] for c in comps), min(c[1] for c in comps), max(c[0] + c[2] for c in comps), max(c[1] + c[3] for c in comps))


def plain_decompose(fig, work_root=WORK):
    """a bitmap: decomposed as it is, or over the rule-free bitmap when its rules were taken out (register reading)"""
    if getattr(fig, "clean", None) is None:
        tidy_labels(fig, os.path.join(work_root, fig.name))
        fig.decompose()
        return
    orig = fig.img
    fig.img = fig.clean
    fig.lab = F.assign(fig.img, fig.cen)
    fig.ocr = F.ocr(os.path.join(work_root, fig.name + "_clean.png"))
    fig.T, fig.labels = fig.text_glyphs()
    tidy_labels(fig, os.path.join(work_root, fig.name))
    fig.decompose()
    fig.img = orig
    fig.lab = F.assign(orig, fig.cen)
    fig.prims = fig.prims + rule_prims(fig, fig.rules)      # the rules go on top: they overlie the fills in the source
    fig.stats["rules"] = len(fig.rules)


def _spans(profile, gap):
    """the runs of True in a 1-D profile, cutting at every run of >= gap False"""
    out, start, empty = [], None, 0
    for i, v in enumerate(profile):
        if v:
            if start is None:
                start = i
            empty = 0
        elif start is not None:
            empty += 1
            if empty >= gap:
                out.append((start, i - empty + 1))
                start, empty = None, 0
    if start is not None:
        out.append((start, len(profile)))
    return out


def text_lines(mask):
    """a cluster of ink cut into its lines of type: at runs of empty rows, and for a tall cluster (type
    turned on its side) at runs of empty columns.  [(row offset, column offset, the line's mask)]."""
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return []
    oy, ox = int(ys.min()), int(xs.min())            # the cluster's own frame
    mask = mask[oy:ys.max() + 1, ox:xs.max() + 1]
    H, W = mask.shape
    if H >= 1.6 * W and H >= 40:                # type turned on its side: one line, whatever the letter spacing
        return [(oy, ox + a, mask[:, a:b]) for a, b in _spans(mask.any(axis=0), 2 * LINE_GAP + 2)]
    out = []
    for a, b in _spans(mask.any(axis=1), LINE_GAP):
        q = mask[a:b, :]
        if q.shape[0] >= 1.6 * q.shape[1] and q.shape[0] >= 40:
            # a line may still hold a vertical run beside a horizontal one
            out.extend((oy + a, ox + c, q[:, c:d]) for c, d in _spans(q.any(axis=0), 2 * LINE_GAP + 2))
        else:
            out.append((oy + a, ox, q))
    return out


def _merge_lines(st, n, gap=18):
    """the clusters of ink that lie on one line with a small gap between them (two words of one label)"""
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    boxes = [tuple(int(v) for v in st[i]) for i in range(1, n)]
    for a in range(len(boxes)):
        xa, ya, wa, ha, _ = boxes[a]
        if min(wa, ha) < 10 or wa <= ha:
            continue                                   # a tick or a dot, or type on its side
        for b in range(a + 1, len(boxes)):
            xb, yb, wb, hb, _ = boxes[b]
            if min(wb, hb) < 10 or wb <= hb:
                continue
            if min(ya + ha, yb + hb) - max(ya, yb) < 0.6 * min(ha, hb):
                continue                               # not on the same line
            if max(xa, xb) - min(xa + wa, xb + wb) <= gap:
                parent[find(b + 1)] = find(a + 1)
    groups = {}
    for k in range(1, n):
        groups.setdefault(find(k), []).append(k)
    return groups


def _joined(text):
    """the reading with the gaps after an all-caps token read as underscores: 'IMPL DEF' -> 'IMPL_DEF',
    'S2 FBS' -> 'S2_FBS', 'Stage 2 Only' unchanged"""
    toks = re.split(r"([ .]+)", text)
    out = []
    for k in range(0, len(toks) - 2, 2):
        m = re.fullmatch(r"([A-Z0-9_]{2,})(\.)?", toks[k])
        join = m is not None and re.match(r"[A-Z]", toks[k + 2]) is not None
        out.append(m.group(1) if join else toks[k])        # a '.' after the token was the underscore too
        out.append("_" if join else toks[k + 1])
    out.append(toks[-1])
    return "".join(out)


def _has_underscore(crop):
    """is there an underscore in this upright crop: a flat dark run at the bottom of the ink, longer than
    any glyph's foot ('TCT_PTR' set in 34 px: a 30 px run three rows below the baseline)"""
    g = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_RGB2GRAY)
    dark = g < 140
    ys, xs = np.nonzero(dark)
    if len(ys) < 12:
        return False
    y1 = int(ys.max()) + 1
    h = y1 - int(ys.min())
    band = dark[max(0, y1 - max(3, int(round(0.08 * h)))):y1]
    run = max((b - a for a, b in _spans(band.any(axis=0), 1)), default=0)
    return run >= max(6, 0.2 * h)


def _read(crop, work, tag):
    """the OCR's reading of a bitmap crop: [(text, confidence)] per line"""
    f = os.path.join(work, "_r_%s.png" % tag)
    cv2.imwrite(f, cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_RGB2BGR))
    return [(o["text"].strip(), o["conf"]) for o in F.ocr(f) if o["text"].strip()]


def _halfwidth(text):
    """the OCR writes full-width brackets and tildes beside Latin type (NFKC on the ASCII block only)"""
    return "".join(chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch for ch in text)


def _variants(crop):
    """an upscaled RGB crop as the OCR sees it twice: as it is, and as hard black on white (small type on
    a tinted fill reads far better thresholded)"""
    grey = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_RGB2GRAY)
    hard = cv2.threshold(grey, 128, 255, cv2.THRESH_BINARY)[1]
    return [("g", crop), ("t", cv2.cvtColor(hard, cv2.COLOR_GRAY2RGB))]


def _known(text):
    return len(T._unknown_tokens(text)) if hasattr(T, "_unknown_tokens") else 0


def _read_part(clean, comp, oy, ox, part, work, tag):
    """the OCR's reading of one line of ink (a slice of `comp` at offset oy, ox): (text, rotation,
    score, upright crop), or None when nothing is read.  Type turned on its side is read both ways up."""
    ys, xs = np.nonzero(part)
    x0, y0, x1, y1 = ox + int(xs.min()), oy + int(ys.min()), ox + int(xs.max()) + 1, oy + int(ys.max()) + 1
    w, h = x1 - x0, y1 - y0
    vert = h >= 1.6 * w and h >= 40
    pad = 6
    crop = clean[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
    crop = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4)
    cands = []
    for vtag, vcrop in _variants(crop):
        if vert:
            for rot, name in ((cv2.ROTATE_90_CLOCKWISE, -90), (cv2.ROTATE_90_COUNTERCLOCKWISE, 90)):
                r = _read(np.ascontiguousarray(cv2.rotate(vcrop, rot)), work, "%s_%d_%s" % (tag, name, vtag))
                if len(r) == 1:
                    cands.append((r[0][1] - 0.1 * _known(r[0][0]), r[0][0], name))
        else:
            r = _read(np.ascontiguousarray(vcrop), work, "%s_%s" % (tag, vtag))
            if r:
                cands.append((sum(c for _, c in r) / len(r) - 0.1 * sum(_known(t) for t, _ in r), " ".join(t for t, _ in r), 0))
    if not cands:
        return None
    score, text, rot = max(cands)
    upright = crop if not rot else cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE if rot < 0 else cv2.ROTATE_90_COUNTERCLOCKWISE)
    return dict(x0=x0, y0=y0, x1=x1, y1=y1, w=w, h=h, rot=rot, text=_halfwidth(text), score=score, upright=upright, n=len(xs))


def register_nodes(fig, work):
    """the texts of a ruled register figure, read from its rule-free bitmap: clusters of ink components
    (a line of type, or a vertical run turned upright), each read by the OCR and set at the size that
    matches its ink extent with the glyph outlines of the font, centred on its ink.  Deterministic in
    place of the probe calibration, which loses its footing on these bitmaps (a field name turned on its
    side inside a narrow cell came out at 4 px, another at 158 px).  Ink the OCR reads nothing into stays
    a shape.  Returns (nodes, labels, text mask); fig.reg_fixes lists the spellings settled here."""
    clean = fig.clean
    dark = (clean.max(axis=2) < 128)
    n, cc, st, _ = cv2.connectedComponentsWithStats(dark.astype(np.uint8), connectivity=8)
    keep = st[:, 4] >= 6
    keep[0] = False
    ink = keep[cc] & dark
    m = cv2.dilate(ink.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    n2, cc2, st2, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    nodes, labels = [], []
    tmask = np.zeros((fig.H, fig.W), bool)
    fig.reg_fixes = []
    for i, members in _merge_lines(st2, n2).items():
        comp = np.isin(cc2, members) & ink
        parts = [(comp, oy, ox, part) for oy, ox, part in text_lines(comp)]
        if len(members) > 1 and len(parts) == 1:
            # clusters joined on a line: one label ('NS_S2_MAT' + 'T[51:32]') or two ('Offset' and the
            # ruler digits)?  Read both ways and keep the reading the OCR is more sure of.
            sep = [(cc2 == k) & ink for k in members]
            sparts = [(c, oy, ox, part) for c in sep for oy, ox, part in text_lines(c)]
            rm = _read_part(clean, comp, *parts[0][1:], work, "%s_%d_m" % (fig.name, i))
            rs = [_read_part(clean, c, oy, ox, part, work, "%s_%d_s%d" % (fig.name, i, j)) for j, (c, oy, ox, part) in enumerate(sparts)]
            if rm is None or (all(r is not None for r in rs) and sum(r["score"] for r in rs) / len(rs) > rm["score"] + 0.05):
                parts = sparts
        for cm, oy, ox, part in parts:
            if part.sum() < 12:
                continue
            r = _read_part(clean, cm, oy, ox, part, work, "%s_%d_%d_%d" % (fig.name, i, oy, ox))
            if r is None or min(r["w"], r["h"]) < 5 or max(r["w"], r["h"]) > 1500:
                continue                                   # not type: a shape for the decomposition
            x0, y0, x1, y1, w, h, rot = r["x0"], r["y0"], r["x1"], r["y1"], r["w"], r["h"], r["rot"]
            text = r["text"]
            if _joined(text) != text and _has_underscore(r["upright"]):
                text = _joined(text)
            if _known(text):
                vs = T._vocab_variants(text)
                if len(vs) == 1 and not _known(vs[0]):
                    fig.reg_fixes.append((text, vs[0]))
                    text = vs[0]
            colr = np.asarray(clean[oy:oy + part.shape[0], ox:ox + part.shape[1]][part], np.float32).mean(axis=0)
            node = dict(text=text, col=fig.col_name(colr), x=(x0 + x1) / 2.0, y=(y0 + y1) / 2.0, size=0.0, bold=False,
                        family=list(REGISTER_FAMILY), rotate=rot, i=len(nodes))
            A, D = ink_extents(text, _node_faces(node))
            node["size"] = (w if rot else h) / max(0.3, A + D) * fig.unit
            nodes.append(node)
            tight = [x0, y0, x1, y1]
            labels.append(dict(text=text, conf=0.0, bg=-1, bgc=np.full(3, 255.0, np.float32), col=colr,
                               ink=int(r["n"]), tight=tight, nglyph=max(1, len(text)), obox=tuple(tight), rot=0, rr_rot=[]))
            d = cv2.dilate(part.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
            ya, yb, xa, xb = max(0, oy - 2), min(fig.H, oy - 2 + d.shape[0]), max(0, ox - 2), min(fig.W, ox - 2 + d.shape[1])
            tmask[ya:yb, xa:xb] |= d[ya - oy + 2:yb - oy + 2, xa - ox + 2:xb - ox + 2]
    return nodes, labels, tmask


def _wild(rep):
    """the calibrated text has lost its footing: many labels with nothing where their glyphs should be"""
    lab = rep.get("labels") or []
    return bool(lab) and sum(1 for r in lab if r["iou"] < 0.3) >= 0.4 * len(lab)


STRIP_ASPECT = 6            # width / height from which a ruled bitmap is a bit-field strip


def _words(cc, st, ids):
    """the ink components of a strip grouped into words: components whose vertical ranges overlap are on
    one line; on a line, a gap wider than half a glyph starts a new word.  [(x0, y0, x1, y1, [ids])]"""
    out = []
    line = None
    for i in sorted(ids, key=lambda i: (st[i][1], st[i][0])):
        x, y, w, h, a = (int(v) for v in st[i])
        if line is not None and y < line["y1"] and y + h > line["y0"]:
            line["ids"].append(i)
            line["y0"], line["y1"] = min(line["y0"], y), max(line["y1"], y + h)
        else:
            line = dict(y0=y, y1=y + h, ids=[i])
            out.append(line)
    words = []
    for line in out:
        hs = [int(st[i][3]) for i in line["ids"]]
        gap = max(5, 0.5 * float(np.median(hs)))
        cur = None
        for i in sorted(line["ids"], key=lambda i: st[i][0]):
            x, y, w, h = (int(v) for v in st[i][:4])
            if cur is not None and x - cur[2] <= gap:
                cur[2], cur[3], cur[4] = max(cur[2], x + w), max(cur[3], y + h), cur[4] + [i]
            else:
                cur = [x, y, x + w, y + h, [i]]
                words.append(cur)
    return words


def _ocr_word(clean, work, tag, box, pad=4):
    """the OCR's reading of one word of ink (a box in the bitmap): grey and thresholded, upscaled until the
    type is about 40 px high; the reading the OCR is most sure of, minus unknown words"""
    x0, y0, x1, y1 = box
    crop = clean[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
    scale = max(3, min(8, int(round(40.0 / max(1, y1 - y0)))))
    crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
    cands = []
    for vtag, vcrop in _variants(crop):
        r = _read(np.ascontiguousarray(vcrop), work, "%s_%s_%d" % (tag, vtag, scale))
        if len(r) == 1:
            cands.append((r[0][1] - 0.1 * _known(r[0][0]), r[0][0]))
    return _halfwidth(max(cands)[1].strip()) if cands else None


def _char_adv(ch, faces):
    """the advance width of one character in em (the font's, or half an em when the font lacks it)"""
    for gs, cmap, upem, _ in faces:
        if ord(ch) in cmap:
            return gs[cmap[ord(ch)]].width / float(upem)
    return 0.5


def _put_underscores(text, fracs, faces):
    """the OCR drops the underscores of a field name: put them back where the bars of ink sit (fracs =
    their positions across the word, 0..1), by the advances of the characters read"""
    out = text
    for f in sorted(fracs):
        if "_" in out:
            break
        adv = [_char_adv(c, faces) for c in out]
        tot = sum(adv) or 1.0
        acc, i = 0.0, len(out)
        for k, a in enumerate(adv):
            if (acc + a / 2) / tot > f:
                i = k
                break
            acc += a
        out = out[:i] + "_" + (out[i + 1:] if i < len(out) and out[i] == " " else out[i:])
    return out


def strip_nodes(fig, work):
    """the texts and tick marks of a bit-field strip (a ruled register figure a line or three high), read
    deterministically from its rule-free bitmap.  Thin tall components are tick marks and become filled
    rectangles; the other ink is grouped into words, each read by the OCR alone and set at the size
    matching its ink with the glyph outlines of the font, centred on its ink; a bar of ink at the foot of
    a word is its underscore.  The ruler cells (between the ticks) number their bits in a regular run, so
    a digit the OCR misreads or drops is settled by the run.  Returns (nodes, labels, text mask, prims)."""
    clean = fig.clean
    H, W = fig.H, fig.W
    # a strip of low resolution (type a dozen pixels high) has thin grey strokes: read them by luminance
    dark = ((clean.mean(axis=2) < 150) if H < 80 else (clean.max(axis=2) < 128))
    n, cc, st, _ = cv2.connectedComponentsWithStats(dark.astype(np.uint8), connectivity=8)
    full = sorted([(y0, y1) for horiz, x0, y0, x1, y1 in fig.rules if horiz and x1 - x0 > 0.9 * W])
    ry0, ry1 = (full[0][1], full[1][0]) if len(full) >= 2 else (-1, -1)   # the ruler row
    ticks, ids, bars = [], [], []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < 3:                                               # the dots of a colon are 2 x 2 at low resolution
            continue
        if w <= 6 and h >= 12 and a >= 0.8 * w * h and ry0 - 3 <= y <= ry1 + 3:
            ticks.append((i, x, y, w, h))                    # a thin filled bar rising from the ruler row: a tick
        elif w <= 6 and h >= 12 and a >= 0.8 * w * h:        # a thin bar elsewhere in the strip: a bracket
            ids.append(i)
        elif h <= 4 and 8 <= w <= 60 and a >= 0.7 * w * h:  # an underscore
            bars.append(i)
        elif h >= 2 and w >= 2:                              # type, or the dots of a colon
            ids.append(i)
    # underscores the rule stripping wiped out: bars of ink in the original just above a horizontal rule,
    # in a gap between glyphs (the clean image keeps only the ones that clear the rule)
    gy = fig.img.max(axis=2) if fig.img.ndim == 3 else fig.img
    extra = []
    for horiz, rx0, ry, rx1, ry1_ in fig.rules:
        if not horiz or rx1 - rx0 < 0.5 * W:
            continue
        for y in range(max(0, ry - 6), ry):
            row = gy[y] < 140
            x = 0
            while x < W:
                if not row[x]:
                    x += 1
                    continue
                s = x
                while x < W and row[x]:
                    x += 1
                if not 8 <= x - s <= 70:
                    continue
                if any(i not in bars and st[i][1] + st[i][3] > y - 1 and st[i][0] < x - 1 and st[i][0] + st[i][2] > s + 1 for i in ids):
                    continue                                   # the foot of a glyph (L, E, Z ...), not a bar
                if any(abs(st[i][0] - s) <= 2 and abs(st[i][0] + st[i][2] - x) <= 2 for i in bars) or \
                        any(abs(e[0] - s) <= 2 and abs(e[0] + e[2] - x) <= 2 for e in extra):
                    continue                                   # the same bar on the row above
                extra.append((s, y, x - s, 1, x - s))
    if extra:
        bars += list(range(n, n + len(extra)))
        st = np.vstack([st, np.array(extra, dtype=st.dtype)])
        n += len(extra)
    tmask = np.zeros((H, W), bool)
    prims = []
    for i, x, y, w, h in ticks:
        colr = clean[y:y + h, x:x + w][cc[y:y + h, x:x + w] == i].mean(axis=0)
        prims.append(dict(kind="rect", rect=(float(x), float(y), float(x + w), float(y + h)), r=0.0, col=fig.nearest_col(colr)))
        tmask[max(0, y - 1):y + h + 1, max(0, x - 1):x + w + 1] = True
    nodes, labels = [], []
    fig.reg_fixes = []

    def add_word(members, text, ruler=False):
        comp = np.isin(cc, members) & dark
        glyph = comp & np.isin(cc, [i for i in members if i not in bars])
        ys, xs = np.nonzero(glyph)
        if not len(xs):
            return None
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        colr = clean[comp].astype(np.float32).mean(axis=0)
        node = dict(text=text, col=fig.col_name(colr), x=(x0 + x1) / 2.0, y=(y0 + y1) / 2.0, size=0.0, bold=False,
                    family=list(REGISTER_FAMILY), rotate=0, i=len(nodes))
        A, D = ink_extents(text, _node_faces(node))
        node["size"] = (y1 - y0) / max(0.3, A + D) * fig.unit
        nodes.append(node)
        tight = [x0, y0, x1, y1]
        L = dict(text=text, conf=0.0, bg=-1, bgc=np.full(3, 255.0, np.float32), col=colr,
                 ink=int(glyph.sum()), tight=tight, nglyph=max(1, len(text)), obox=tuple(tight), rot=0, rr_rot=[])
        if ruler:
            L["ruler"] = True
        labels.append(L)
        tmask[:] |= cv2.dilate(comp.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        return len(nodes) - 1

    words = _words(cc, st, ids + bars)
    hidden = []                                               # synthetic bars: [x0, y, w, h, area]
    for a_, b_ in zip(words, words[1:]):
        if a_[1] < b_[3] and b_[1] < a_[3]:                  # the same line
            gap = b_[0] - a_[2]
            hs = [int(st[i][3]) for i in a_[4] + b_[4] if i not in bars]
            lim = max(5, 0.5 * float(np.median(hs))) if hs else 5
            yb = max(a_[3], b_[3])
            # not in the ruler row (its digits stand apart by design), and a rule lies right under the line
            if ry1 + 3 < yb and lim < gap <= 2.0 * lim and any(horiz and rx1 - rx0 > 0.9 * W and 0 <= ry - yb <= 6
                                                             for horiz, rx0, ry, rx1, _ in fig.rules):
                hidden.append([a_[2], yb - 2, gap, 1, gap])
    if hidden:
        st = np.vstack([st, np.array(hidden, dtype=st.dtype)])
        bars += list(range(n, n + len(hidden)))
        n += len(hidden)
    words = _words(cc, st, ids + bars)
    for k, (x0, y0, x1, y1, members) in enumerate(words):
        glyph = [i for i in members if i not in bars]
        if not glyph or sum(int(st[i][4]) for i in members) < 20:
            continue
        text = _ocr_word(clean, work, "%s_%d" % (fig.name, k), (x0, y0, x1, y1))
        if not text or len(text) > 60:
            continue                                           # not type: a shape for the decomposition
        if _known(text):
            vs = T._vocab_variants(text)
            if len(vs) == 1 and not _known(vs[0]):
                fig.reg_fixes.append((text, vs[0]))
                text = vs[0]
        if bars and any(i in bars for i in members) and "_" not in text:
            faces = _node_faces(dict(family=list(REGISTER_FAMILY), bold=False))
            fr = [(st[i][0] + st[i][2] / 2.0 - x0) / float(x1 - x0) for i in members if i in bars]
            new = _put_underscores(text, fr, faces)
            if new != text:
                fig.reg_fixes.append((text, new))
                text = new
        add_word(members, text)

    # the ruler: the cells between the ticks (and the short vertical rules) number their bits in a run
    # the ruler row lies between the first two full-width rules; its cell walls are the vertical rules
    # and tick marks that start at or above the top of that row (the border lines and the ticks, not the
    # upright strokes of the type below it)
    full = sorted([(y0, y1) for horiz, x0, y0, x1, y1 in fig.rules if horiz and x1 - x0 > 0.9 * W])
    xs, ry0, ry1 = [], None, None
    if len(full) >= 2:
        ry0, ry1 = full[0][1], full[1][0]
        xs = sorted(set([round(x + w / 2.0, 1) for _, x, y, w, h in ticks if y <= ry0 + 3]
                        + [round((x0 + x1) / 2.0, 1) for horiz, x0, y0, x1, y1 in fig.rules if not horiz and y0 <= ry0 + 3]))
    ded = []
    for x in xs:
        if not ded or x - ded[-1] > 3:
            ded.append(x)
    xs = ded
    cells = []
    if len(xs) >= 9:
        med = float(np.median(np.diff(xs)))
        cells = [(xs[j], xs[j + 1]) for j in range(len(xs) - 1) if 0.75 * med <= xs[j + 1] - xs[j] <= 1.25 * med]
    if len(cells) >= 8:
        info = []
        for xa, xb in cells:
            members = [i for i in ids if i not in bars and xa <= st[i][0] + st[i][2] / 2.0 < xb
                       and st[i][1] >= ry0 - 2 and st[i][1] + st[i][3] <= ry1 + 2]
            in_cell = [k for k, nd in enumerate(nodes) if nd["rotate"] == 0 and xa <= nd["x"] < xb and ry0 - 4 <= nd["y"] <= ry1 + 4]
            info.append((xa, xb, members, in_cell))
        for direction in (-1, 1):                 # bits numbered down to the right (31 .. 0), or up
            votes, nd = {}, 0
            for j, (xa, xb, members, in_cell) in enumerate(info):
                if len(in_cell) == 1 and nodes[in_cell[0]]["text"].isdigit():
                    nd += 1
                    key = int(nodes[in_cell[0]]["text"]) - direction * j
                    votes[key] = votes.get(key, 0) + 1
            if votes and max(votes.values()) >= max(3, 0.6 * nd):   # the digits the OCR read mostly agree
                a0 = max(votes, key=votes.get)
                break
        else:
            direction, a0 = 0, 0
        if direction:
            fig.ruler = (a0, a0 + direction * (len(info) - 1))
            for j, (xa, xb, members, in_cell) in enumerate(info):
                if not 0 <= a0 + direction * j <= 511:
                    continue
                want = str(a0 + direction * j)
                if in_cell:
                    k = in_cell[0]
                    if nodes[k]["text"] != want:              # the run of bits settles a misread digit
                        fig.reg_fixes.append((nodes[k]["text"], want))
                        nodes[k]["text"] = labels[k]["text"] = want
                        labels[k]["nglyph"] = len(want)
                    labels[k]["ruler"] = True
                elif members and sum(int(st[i][4]) for i in members) >= 20:
                    add_word(members, want, ruler=True)       # a cell the OCR read nothing into
    return nodes, labels, tmask, prims


def _palette_index(cen, mean, min_dist=16.0):
    """index of the palette colour nearest to `mean`, appending it when nothing is within min_dist
    (near-duplicate centres would scatter the noisy source pixels over several layers)"""
    d = np.sqrt(((np.asarray(cen, np.float32) - np.asarray(mean, np.float32)) ** 2).sum(axis=1))
    i = int(d.argmin()) if len(d) else -1
    if i >= 0 and d[i] < min_dist:
        return i
    cen.append(np.asarray(mean, np.float32))
    return len(cen) - 1


def recolor_fills(fig, min_lum=150, min_dist=10.0, min_px=200):
    """Pale fills get their own colour.  The k-means palette (palette(): clusters nearer than 40 merge)
    folds pale tints - a pink band, a mint band - into one light grey, so the figure is drawn with bands
    of the wrong colour.  Every light fill whose source pixels are a tint of its palette colour gets that
    tint (appended to the palette; the source is labelled again so that the comparison sees the same
    layers on both sides)."""
    if getattr(fig, "soft", False):                  # traced band by band from the source itself: its colours are exact
        return 0
    H, W = fig.img.shape[:2]
    cen = [c.copy() for c in fig.cen]
    extra = {}
    light = fig.img.min(axis=2) >= min_lum
    for p in fig.prims:
        k = p.get("t") or p.get("kind")
        if k not in ("fill", "poly", "rect", "rrect", "ellipse"):
            continue
        c = fig.cen[p["col"]]
        if c.min() < min_lum:
            continue
        m = np.zeros((H, W), np.uint8)
        if k == "fill":
            cv2.fillPoly(m, [np.asarray(p["outer"], np.int32).reshape(-1, 1, 2)], 1)
            for h in p["holes"]:
                cv2.fillPoly(m, [np.asarray(h, np.int32).reshape(-1, 1, 2)], 0)
        elif k == "poly":
            cv2.fillPoly(m, [np.asarray(p["pts"], np.int32).reshape(-1, 1, 2)], 1)
        elif k in ("rect", "rrect"):
            x0, y0, x1, y1 = [int(round(v)) for v in p["rect"]]
            cv2.rectangle(m, (x0, y0), (x1, y1), 1, -1)
        else:
            cx, cy = p["c"]
            cv2.ellipse(m, (int(round(cx)), int(round(cy))), (int(round(p["rx"])), int(round(p["ry"]))), 0, 0, 360, 1, -1)
        sel = (m > 0) & (fig.lab == p["col"]) & light
        if int(sel.sum()) < min_px:
            continue
        mean = fig.img[sel].mean(axis=0)
        if float(np.sqrt(((mean - c) ** 2).sum())) < min_dist:
            continue
        i = _palette_index(cen, mean)
        if i >= len(fig.cen):
            extra[i] = True
        p["col"] = i
    if extra:
        fig.cen = np.stack(cen).astype(np.float32)
        fig.lab = F.assign(fig.img, fig.cen)
        fig.stats["recolor"] = len(extra)
    return len(extra)


def tint_fills(fig, min_lum=150, min_area=400):
    """Pale bands of the source that the decomposition left out.  A tint the palette folds into light
    grey yields thin, broken colour layers once the text is taken out, and the fills traced from those
    layers cover only part of a band.  Every light region (darkest channel 150..235) that is thick
    becomes one filled polygon of its mean colour, drawn underneath everything else."""
    if getattr(fig, "soft", False):                  # traced band by band from the source itself: its colours are exact
        return 0
    H, W = fig.img.shape[:2]
    dark = fig.img.min(axis=2)
    pal = [i for i, c in enumerate(fig.cen) if c.min() >= min_lum]
    if not pal:
        return 0
    mask = (dark >= min_lum) & (dark < 236) & np.isin(fig.lab, pal)
    n, cc, st, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    cen = [c.copy() for c in fig.cen]
    adds = []
    k5 = np.ones((5, 5), np.uint8)
    for i in range(1, n):
        if st[i, 4] < min_area:
            continue
        comp = cc == i
        thick = F.thick_map(comp) > T.FILL_MIN_THICK
        if int(thick.sum()) < 0.4 * int(comp.sum()):
            continue                                   # a fringe around glyphs, not a band
        mean = fig.img[comp & thick].mean(axis=0)
        grown = cv2.morphologyEx((cv2.dilate(thick.astype(np.uint8), k5) & comp.astype(np.uint8)), cv2.MORPH_CLOSE, k5)
        cnts, _ = cv2.findContours(grown, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        ci = _palette_index(cen, mean)
        for c in cnts:
            if cv2.contourArea(c) < min_area:
                continue
            pts = cv2.approxPolyDP(c, 1.0, True).reshape(-1, 2).astype(float) + 0.5
            adds.append(dict(t="poly", pts=[tuple(p) for p in pts], col=ci))
    if adds:
        fig.cen = np.stack(cen).astype(np.float32)
        fig.lab = F.assign(fig.img, fig.cen)
        fig.prims = adds + fig.prims
        fig.stats["tint_fills"] = len(adds)
    return len(adds)


def _fit_iou(gimg, src_mask):
    """the glyph match of a probe's ink with the label's ink, both stretched to the label's box"""
    if gimg is None or gimg.size == 0 or src_mask.size == 0:
        return 0.0
    pm = cv2.resize(gimg, (src_mask.shape[1], src_mask.shape[0]), interpolation=cv2.INTER_LINEAR) > 0.5
    inter = float((pm & src_mask).sum())
    union = float((pm | src_mask).sum())
    return inter / union if union else 0.0


def _spell_candidates(tok):
    """document words and English words of about the token's length that start with the same letter,
    within two or three characters of it: the spellings the OCR could have garbled ('Paybad' -> 'Payload')"""
    V, _, W = T._vocab()
    low = tok.lower()
    dmax = 1 if len(tok) <= 3 else (3 if len(tok) <= 8 else 4)
    out = []
    seen = set()
    for w in list(V.keys()) + [x for x in W if len(x) >= 4]:
        if w in seen or len(w) < 3 or w[0].lower() != tok[0].lower() or w.lower() == low:
            continue
        seen.add(w)
        if abs(len(w) - len(tok)) > dmax:
            continue
        if T._edist(w.lower(), low) <= dmax and T._token_known(w) and not w.isdigit():
            out.append(w)
    return sorted(out, key=lambda w: T._edist(w.lower(), low))


_LOOKALIKE = {"o": "0", "O": "0", "Q": "0", "D": "0", "l": "1", "I": "1", "i": "1", "|": "1",
              "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "g": "9", "q": "9", "A": "4"}


def _lookalikes(t, V):
    """readings of t in which one letter that looks like a digit is the digit ('Byteo' -> 'Byte0'), when
    that is a word of the document (at any type size: a letter for a digit is a misreading, not a small
    type problem)"""
    out = []
    for tok in set(re.findall(r"[A-Za-z][A-Za-z0-9_]*", t)):
        if tok in V:
            continue
        for k, ch in enumerate(tok):
            for d in _LOOKALIKE.get(ch, ""):
                w = tok[:k] + d + tok[k + 1:]
                if w in V and V[w] >= 2:
                    out.append(t.replace(tok, w))
    return out


def settle_tiny(fig, nodes):
    """small type read with a word the document does not use ('Paybad', 'Bbcb').  The reading of type
    this small is not to be trusted, so the nearest spelling made of the document's words is taken for
    it (two characters at most; the first letter kept); a label without such a spelling is left to the
    outline pass."""
    out = []
    V = T._vocab()[0]
    for n in nodes:
        t = n["text"]
        tiny = n.get("size", 99.0) / fig.unit < T.TINY_TYPE
        variants = list(T._vocab_variants(t))
        if not (T._unknown_tokens(t) or T._odd_chars(t)) or not (tiny or _lookalikes(t, V) or variants):
            continue
        toks = lambda q: re.findall(r"[A-Za-z][A-Za-z0-9_]*", q)
        base = toks(t)
        best = None
        for v in variants + _lookalikes(t, V):
            if v == t or T._unknown_tokens(v) or T._odd_chars(v) or v[0] != t[0]:
                continue
            d = T._edist(t, v)
            if tiny:
                if d > 2 and not (d <= 3 and len(t) >= 6):
                    continue
            elif d != 1:
                continue                   # type that can be read: only a reading one character from the document's
            if not all(tk in V and (tiny or V[tk] >= 5) for tk in toks(v) if tk not in base):
                continue                   # the changed word must be a word of the document, not merely an English one
            if best is None or d < best[0] or (d == best[0] and len(v) < len(best[1])):
                best = (d, v)
        if best is None:
            continue
        i = n.get("i")
        L = fig.labels[i] if (i is not None and 0 <= i < len(fig.labels)) else None
        if L is None:
            continue
        L["vocab_read"], L["text"], L["negative"] = t, best[1], False
        n["text"] = best[1]
        out.append((i, t, best[1]))
    return out


def vocab_fit(fig, nodes, work):
    """the spelling of a label whose words are not words of the document, settled by the glyphs: every
    document spelling within two or three characters of the unknown token is set in the label's font and
    compared with the label's ink; it replaces the reading when it matches clearly better.  Returns the
    changes as (index, old, new, readings)."""
    todo = []
    for n in nodes:
        i = n.get("i")
        L = fig.labels[i] if (i is not None and 0 <= i < len(fig.labels)) else None
        if L is None or n.get("rotate") or not n.get("setup"):
            continue
        text = n["text"]
        toks = [tk for tk in T._TOKEN.findall(unicodedata.normalize("NFKC", text)) if not T._token_known(tk)]
        if not toks:
            continue
        cands = []
        for tk in toks:
            if len(tk) < 3 or tk.isdigit():
                continue
            for w in _spell_candidates(tk)[:60]:
                new = text.replace(tk, w, 1)
                if new != text and not T._unknown_tokens(new) and new not in cands:
                    cands.append(new)
        if cands:
            todo.append((n, L, text, cands[:60]))
    if not todo:
        return []
    fams, cells, keys = [], [], {}
    for n, L, text, cands in todo:
        fk = (n["famname"], n["setup"])
        if fk not in keys:
            keys[fk] = len(fams)
            fams.append((None, n["famname"], n["setup"]))
        f = keys[fk]
        for v, t in enumerate([text] + cands):
            cells.append(((n["i"], bool(n["bold"]), v), t, f, bool(n["bold"])))
    try:
        boxes, ink = T._probe(fig, work, fams, cells, "fit")
    except Exception as ex:                      # a font that fails to load here must not lose the figure
        print("  vocab_fit: probe failed: %r" % (ex,))
        return []
    changes = []
    for n, L, text, cands in todo:
        x0, y0, x1, y1 = [int(round(v)) for v in L["tight"]]
        crop = fig.img[max(0, y0 - 2):y1 + 2, max(0, x0 - 2):x1 + 2]
        if crop.size == 0:
            continue
        m = crop.min(axis=2) < 150
        ys, xs = np.nonzero(m)
        if len(xs) == 0:
            continue
        src = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        i0 = (n["i"], bool(n["bold"]), 0)
        g0 = ink.get(i0)
        old_iou = _fit_iou(g0[5], src) if g0 else 0.0
        best = (old_iou, 0)
        for v in range(1, len(cands) + 1):
            g = ink.get((n["i"], bool(n["bold"]), v))
            if g:
                val = _fit_iou(g[5], src)
                if val > best[0]:
                    best = (val, v)
        if os.environ.get("SVGBUILD_FIT_DEBUG"):
            vals = [(round(_fit_iou(ink[(n["i"], bool(n["bold"]), v)][5], src), 3), cands[v - 1]) for v in range(1, len(cands) + 1)
                    if (n["i"], bool(n["bold"]), v) in ink]
            print("  FIT %r old %.3f; best: %s" % (text, old_iou, sorted(vals, reverse=True)[:4]))
        if best[1] and best[0] >= 0.5 and best[0] >= old_iou + 0.10:
            new = cands[best[1] - 1]
            n["text"] = new
            L["text"] = new
            L["vocab_fit"] = (text, new, round(old_iou, 3), round(best[0], 3))
            L["negative"] = False
            changes.append((n["i"], text, new, ["%.2f -> %.2f" % (old_iou, best[0])]))
    return changes


def vocab_relabel(fig, nodes, work):
    """a second reading of every label with a word that is not a word of the document ('Pavbad',
    'F |it0 B yte0').  The label's ink is upscaled three times over and read grey and thresholded; a
    reading whose words are all known, of about the width of the first reading, replaces it.  The
    label keeps its place (it is the same ink); its evidence is recorded in the label."""
    changes = []
    for n in nodes:
        i = n.get("i")
        L = fig.labels[i] if (i is not None and 0 <= i < len(fig.labels)) else None
        if L is None:
            continue
        old = n["text"]
        if not _known(old):
            continue
        x0, y0, x1, y1 = [int(round(v)) for v in L["tight"]]
        crop = fig.img[max(0, y0 - 2):y1 + 2, max(0, x0 - 2):x1 + 2]
        if crop.size == 0 or crop.shape[0] < 4:
            continue
        cjk = any("\u4e00" <= ch <= "\u9fff" for ch in old)
        tw_old = text_width(n)
        best = None
        for scale in (3, 5, 8):
            big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
            for vtag, vcrop in _variants(big):
                for text, conf in _read(vcrop, work, "v%d%s%d" % (i, vtag, scale)):
                    text = _halfwidth(" ".join(text.split()))
                    if len(text) < 2 or _known(text):
                        continue
                    if cjk != any("\u4e00" <= ch <= "\u9fff" for ch in text):
                        continue                           # the two readings are not the same kind of text
                    ratio = text_width(dict(n, text=text)) / max(tw_old, 1e-6)
                    if not 0.75 <= ratio <= 1.3:
                        continue                           # a word lost or a neighbour gained
                    score = conf + 0.02 * scale
                    if best is None or score > best[0]:
                        best = (score, text)
        if best and best[1] != old:
            n["text"] = best[1]
            L["text"] = best[1]
            L["vocab_read"] = old
            L["negative"] = False                       # the new text is itself one of the re-readings
            changes.append((i, old, best[1], [best[1]]))
    return changes


def _ruled_reading(path, unit, work2, work_root, reader, verbose):
    """a ruled bitmap read the deterministic way: the rules taken out and put back as exact line
    primitives (on top), the text read by `reader` (register_nodes or strip_nodes).  Returns the candidate
    (fig, nodes, rep, verdict); its files are in work2."""
    os.makedirs(work2, exist_ok=True)
    fig2 = F.Fig(path, unit_pt=unit)
    strip_rules(fig2, work_root)
    extra = []
    if fig2.name in SCRIPTS:                      # its type is set by hand: no reader, but the mask of the hand-set items
        script_labels(fig2, img=fig2.clean)
        nodes2, labels, tmask, extra = None, fig2.labels, fig2.T, []
    elif reader is register_nodes:
        nodes2, labels, tmask = reader(fig2, work2)
    else:
        nodes2, labels, tmask, extra = reader(fig2, work2)
    fig2.labels = labels
    orig = fig2.img
    fig2.img, fig2.lab, fig2.T, fig2.prims = fig2.clean, F.assign(fig2.clean, fig2.cen), tmask, []
    fig2.decompose()
    fig2.img, fig2.lab = orig, F.assign(orig, fig2.cen)
    fig2.prims = extra + fig2.prims + rule_prims(fig2, fig2.rules)   # the rules go on top: they overlie the fills in the source
    fig2.stats["rules"] = len(fig2.rules)
    fig2.text_changes = []
    fig2.ruled = reader is register_nodes          # its shapes are only decompose() + rules: an outline pass may redo them
    recolor_fills(fig2)
    tint_fills(fig2)
    nodes2, rep2 = build_svg(fig2, work2, nodes=nodes2, verbose=verbose)
    return (fig2, nodes2, rep2, T.verdict(fig2, rep2))


def _adopt(cand, best, work, work2):
    """keep the ruled reading when it passes, or when neither passes and its shapes line up better"""
    if cand[3] or not best[3] and cand[2]["ink"]["iou"] > best[2]["ink"]["iou"] + 0.005:
        for f in os.listdir(work2):                   # the ruled reading is the figure: its files are the record
            os.replace(os.path.join(work2, f), os.path.join(work, f))
        return cand
    return best


# Figures whose type is mathematics with subscripts: a full-size italic letter and a smaller run below the line
# (g0, gN-K-1, "m0, ..., mK-2, mK-1").  The OCR reads such a label as one line ('9N-K-1', 'Po'), so every item is
# set down by hand: (x0, y0, x1, y1, text, italic) -- the box holds the item's glyphs and nothing else (the dark
# components whose centre lies in it).  The readings rest on the glyphs themselves (the five top-row letters are
# one glyph, normalized correlation >= 0.93, which the OCR read g twice; K against N likewise), on the OCR of the
# enlarged runs (N-K-1, N-K-2, K-1, 2T-1) and on the notation of the chapter (g_i, p_j, m_k, N-K).
TRACE_ALL = {"p402_f1"}        # figures whose type could not be attributed to its boxes line by line (the OCR gave the
                              # words of several boxes in each): every line of type is traced, no reading is claimed


SCRIPTS = {
    "p027_f0": [                                            # 图 3-4 RS FEC 编码电路 (ch03.tex:189)
        (60, 50, 85, 90, "g", 1), (85, 56, 103, 82, "0", 0),
        (389, 50, 413, 90, "g", 1), (413, 56, 429, 82, "1", 0),
        (719, 50, 743, 90, "g", 1), (743, 56, 761, 82, "2", 0),
        (1193, 50, 1218, 88, "g", 1), (1219, 56, 1286, 82, "N-K-1", 1),
        (1627, 50, 1652, 90, "g", 1), (1652, 56, 1702, 82, "N-K", 1),
        (356, 250, 376, 284, "p", 1), (376, 262, 392, 286, "0", 0),
        (689, 250, 710, 284, "p", 1), (710, 262, 721, 286, "1", 0),
        (1189, 250, 1211, 284, "p", 1), (1211, 262, 1270, 284, "N-K-2", 1),
        (1518, 250, 1539, 284, "p", 1), (1539, 262, 1600, 284, "N-K-1", 1),
        (1330, 364, 1366, 391, "m", 1), (1366, 370, 1392, 396, "0,", 0), (1404, 381, 1413, 391, ".", 0), (1413, 381, 1422, 391, ".", 0),
        (1423, 381, 1431, 391, ".", 0), (1431, 381, 1442, 396, ",", 0),
        (1454, 364, 1490, 391, "m", 1), (1490, 370, 1546, 396, "K-2,", 1),
        (1552, 364, 1587, 391, "m", 1), (1587, 370, 1624, 396, "K-1", 1),
        (1930, 395, 1953, 432, "p", 1), (1953, 400, 1979, 428, "0,", 0), (1990, 412, 1999, 423, ".", 0), (1999, 412, 2008, 423, ".", 0),
        (2009, 412, 2021, 423, ".", 0),
        (2032, 395, 2056, 432, "p", 1), (2056, 400, 2137, 427, "N-K-1,", 1),
        (2149, 395, 2185, 422, "m", 1), (2185, 400, 2204, 426, "0", 0), (2213, 412, 2222, 423, ".", 0), (2222, 412, 2231, 423, ".", 0),
        (2232, 412, 2243, 423, ".", 0),
        (2255, 395, 2291, 422, "m", 1), (2291, 400, 2328, 423, "K-1", 1),
        (1700, 512, 1724, 549, "p", 1), (1724, 518, 1749, 545, "0,", 0),
        (1761, 512, 1786, 549, "p", 1), (1784, 518, 1797, 545, "1", 0), (1800, 529, 1809, 540, ".", 0), (1809, 529, 1818, 540, ".", 0),
        (1818, 529, 1830, 540, ".", 0),
        (1842, 512, 1867, 549, "p", 1), (1867, 518, 1935, 542, "N-K-1", 1),
        (1693, 598, 1715, 633, "p", 1), (1715, 607, 1738, 631, "0,", 0),
        (1753, 598, 1776, 633, "p", 1), (1774, 606, 1787, 632, "1", 0), (1787, 616, 1797, 627, ".", 0), (1798, 616, 1809, 627, ".", 0),
        (1810, 616, 1822, 627, ".", 0),
        (1837, 598, 1859, 633, "p", 1), (1859, 607, 1909, 630, "2T-1", 1),
    ],
}


SCRIPT_FONT = {"p027_f0": ["Times New Roman", "Times", "serif"]}     # the face of the hand-set type


def set_script_type(fig, nodes):
    """the hand-set items (svgbuild.SCRIPTS) are set in the figure's serif face, at the size whose ink is as tall
    as the item's own ink (the calibration probes the sans-serif faces; their height is not the serif's)."""
    n_set = 0
    for n in nodes:
        L = fig.labels[n["i"]]
        if not L.get("script"):
            continue
        n["family"] = list(SCRIPT_FONT[fig.name])
        faces = _node_faces(n)
        A, D = ink_extents(str(n["text"]), faces) if faces else (0.0, 0.0)
        h = float(L["tight"][3] - L["tight"][1] - 2)
        if A + D > 1e-6 and h > 0.0:
            n["size"] = h / (A + D) * fig.unit
        # 'middle' anchors the string by its advance; the item was placed by the centre of its ink: move the anchor
        # by the distance between the two in the face that draws it
        pen, x0, x1 = 0.0, None, None
        for ch in str(n["text"]):
            for face in faces:
                gs, cmap, upem, _ = face
                g = cmap.get(ord(ch))
                if g is None:
                    continue
                b = _bounds(face, g)
                if b:
                    x0 = pen + b[0] / upem if x0 is None else min(x0, pen + b[0] / upem)
                    x1 = pen + b[2] / upem if x1 is None else max(x1, pen + b[2] / upem)
                pen += gs[g].width / float(upem)
                break
        if x0 is not None and x1 is not None:
            n["x"] += ((x0 + x1) / 2.0 - pen / 2.0) * n["size"] / fig.unit
        n_set += 1
    return n_set


def script_labels(fig, img=None):
    """the type of a figure set by hand (SCRIPTS): the glyph mask of its items and their labels in place of the
    OCR's labels, so that no glyph of them is left to the decomposition and every item is calibrated on its own
    ink (a full-size letter and its subscript apart, at their own sizes).  `img` is the image to read the glyphs
    on (the one with the rules taken out, in the ruled reading)."""
    img = fig.img if img is None else img
    dark = (img.min(axis=2) < 150).astype(np.uint8)
    n, cc, st, cen = cv2.connectedComponentsWithStats(dark, connectivity=8)
    ker = np.ones((3, 3), np.uint8)
    T = np.zeros((fig.H, fig.W), bool)
    labels = []
    for (x0, y0, x1, y1, text, ital) in SCRIPTS[fig.name]:
        # a glyph is small; a wire of the drawing crossing the box has a centre in it too, and is not type
        ids = [k for k in range(1, n) if x0 <= cen[k][0] < x1 and y0 <= cen[k][1] < y1 and st[k][4] >= 3
               and st[k][2] <= 60 and st[k][3] <= 45]
        assert ids, "no glyph of %r lies in %s of %s" % (text, (x0, y0, x1, y1), fig.name)
        m = np.isin(cc, ids)
        grown = cv2.dilate(m.astype(np.uint8), ker).astype(bool)
        T |= grown
        ys, xs = np.nonzero(m)
        tight = [int(xs.min()) - 1, int(ys.min()) - 1, int(xs.max()) + 2, int(ys.max()) + 2]
        inkpx = grown & (img.min(axis=2) < 222)
        colr = img[inkpx].astype(np.float32).mean(axis=0) if inkpx.any() else np.zeros(3, np.float32)
        labels.append(dict(text=text, conf=1.0, bg=-1, bgc=np.full(3, 255.0, np.float32), col=colr, ink=int(m.sum()),
                           tight=tight, nglyph=len(ids), obox=tuple(tight), rot=0, rr_rot=[], italic=bool(ital), script=True,
                           manual="set down by hand from the glyphs and the notation of the chapter", evidence=[]))
    fig.T = T
    fig.labels = labels
    return len(labels)


def process(path, unit=None, verbose=True, work_root=WORK, rules=True):
    """one bitmap end to end: decompose -> calibrate -> SVG -> render -> compare.  A bit-field strip is
    read the deterministic strip way first.  Otherwise the probe calibration comes first; when it loses
    its footing on a ruled register figure (the shapes do not line up, or the labels are set wild), the
    figure is read the register way and the better result is kept."""
    name = os.path.splitext(os.path.basename(path))[0]
    fig = F.Fig(path, unit_pt=unit if unit is not None else T.unit_for(path))
    work = os.path.join(work_root, name)
    os.makedirs(work, exist_ok=True)
    if fig.name in SCRIPTS:                                   # mathematics with subscripts: its type is set by hand
        script_labels(fig)
    nrules = len(long_rules(fig.img)[0]) if rules else 0        # counted only: the generic reading keeps its rules
    if os.environ.get("SVGBUILD_NO_REGISTER"):        # debugging: the generic reading alone
        plain_decompose(fig, work_root)
        if fig.name not in F.SOFT:
            recolor_fills(fig)
            tint_fills(fig)
        nodes, rep = build_svg(fig, work, verbose=verbose)
        return (fig, nodes, rep, T.verdict(fig, rep))
    if fig.W > STRIP_ASPECT * fig.H and nrules >= 3 and fig.name not in SCRIPTS:
        work2 = work + "_strip"
        cand = _ruled_reading(path, fig.unit, work2, work_root, strip_nodes, verbose)
        if cand[3]:
            for f in os.listdir(work2):
                os.replace(os.path.join(work2, f), os.path.join(work, f))
            shutil.rmtree(work2, ignore_errors=True)
            return cand
    plain_decompose(fig, work_root)
    if fig.name not in F.SOFT:                        # bands of tone already carry the colour of their own pixels
        recolor_fills(fig)
        tint_fills(fig)
    nodes, rep = build_svg(fig, work, verbose=verbose)
    best = (fig, nodes, rep, T.verdict(fig, rep))
    if fig.W > STRIP_ASPECT * fig.H and nrules >= 3:
        best = _adopt(cand, best, work, work2)
        shutil.rmtree(work2, ignore_errors=True)
    if nrules >= 4 and fig.name not in SCRIPTS and not best[3] and (best[2]["ink"]["iou"] < T.INK_IOU or _wild(best[2])):
        if verbose:
            print("  register reading (the calibration lost its footing: ink %.3f, %d of %d labels without glyphs)"
                  % (best[2]["ink"]["iou"], sum(1 for r in best[2]["labels"] if r["iou"] < 0.3), len(best[2]["labels"])))
        work2 = work + "_reg"
        cand = _ruled_reading(path, fig.unit, work2, work_root, register_nodes, verbose)
        best = _adopt(cand, best, work, work2)
        shutil.rmtree(work2, ignore_errors=True)
    return best


def source_png(ch, base, repo=T.F.REPO):
    """the deleted source bitmap of an installed figure, restored from git into /tmp/svgpilot/t/"""
    dst = "/tmp/svgpilot/t/%s.png" % base
    if not os.path.exists(dst):
        for rev in ("HEAD", "d10fae1", "3c925d6", "96214e9", "7d889c4", "f11dc2c", "40c855d"):
            r = subprocess.run(["git", "-C", repo, "show", "%s:figures/%s/%s.png" % (rev, ch, base)], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")})
            if r.returncode == 0 and r.stdout[:4] == b"\x89PNG":
                open(dst, "wb").write(r.stdout)
                break
        else:
            raise RuntimeError("source png of %s/%s not found in git" % (ch, base))
    return dst


def process_tikz(tex, png, verbose=True, work_root=WORK):
    """an installed TikZ figure -> SVG with the same shapes, texts, fonts and positions compared with the source like a new figure."""
    name = os.path.splitext(os.path.basename(tex))[0]
    fig = F.Fig(png, unit_pt=T.unit_for(png))
    fig.decompose()
    body, nodes = from_tikz(tex, fig)
    for i, (x, y) in NODE_FIX.get(name, {}).items():
        nodes[i]["x"], nodes[i]["y"] = x, y
    match_labels(fig, nodes)
    nodes, rep = build_svg(fig, os.path.join(work_root, name), nodes=nodes, body=body, verbose=verbose)
    return fig, nodes, rep, T.verdict(fig, rep)


# ------------------------------------------------------------------ fragments that are bitmaps
def fragment_image(pdf):
    """the bitmap a clipped fragment (figures/<ch>/<name>.pdf, a page cut out of the source) shows: its page
    rect, the bitmap's rect in bp and the image dict.  Everything else of the clipped page lies outside the
    fragment page or under the bitmap."""
    d = pymupdf.open(pdf)
    p = d[0]
    page = p.rect
    best = None
    for im in p.get_images(full=True):
        for r in p.get_image_rects(im[0]):
            a = (r & page).get_area()
            if best is None or a > best[0]:
                best = (a, im[0], r)
    if best is None or best[0] <= 0:
        raise RuntimeError("%s shows no bitmap" % pdf)
    info = d.extract_image(best[1])
    d.close()
    return page, best[2], info


def process_fragment(pdf, verbose=True, work_root=WORK):
    """figures/<ch>/<name>.pdf, a clipped fragment whose visible content is one embedded bitmap: the bitmap is
    redrawn like any other figure, in its own pixels (unit = its scale in the fragment).  The bitmap is taken
    as the fragment shows it (the JPEG may carry an SMask that turns it into black-on-white), i.e. rendered
    at one pixel per bitmap pixel.  The fragment page and the bitmap's place in it are recorded
    (<name>_frag.json) so that install() composes a fragment-sized SVG."""
    name = os.path.splitext(os.path.basename(pdf))[0]
    page, r, info = fragment_image(pdf)
    unit = r.width / info["width"] * 72.27 / 72.0
    d = pymupdf.open(pdf)
    s = r.width / info["width"]                                  # bp per bitmap pixel
    pm = d[0].get_pixmap(matrix=pymupdf.Matrix(1.0 / s, 1.0 / s), clip=r, alpha=False)
    d.close()
    os.makedirs("/tmp/svgpilot/frag", exist_ok=True)
    png = "/tmp/svgpilot/frag/%s.png" % name
    rgb = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
    cv2.imwrite(png, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    os.makedirs(os.path.join(work_root, name), exist_ok=True)
    json.dump({"pdf": pdf, "page": list(page), "rect": list(r), "W": info["width"], "H": info["height"]},
              open(os.path.join(work_root, name, name + "_frag.json"), "w"), indent=1)
    fig, nodes, rep, ok = process(png, unit=unit, verbose=verbose, work_root=work_root)
    return fig, nodes, rep, ok


def fragment_svg(ch, base, work_root, frag):
    """the installed SVG of a fragment figure as text: the canvas is the clipped fragment page (coordinates in
    bp), the redrawn bitmap sits in a nested <svg> at the bitmap's rect and keeps its own pixel coordinates."""
    lines = open(os.path.join(work_root, base, base + ".svg"), encoding="utf-8").read().split("\n")
    lines = lines[next(i for i, ln in enumerate(lines) if ln.startswith("<svg")) + 1:]   # inside the kernel's root
    while lines and not lines[-1].strip():                                       # blank line, then the root's </svg>
        lines.pop()
    assert lines and lines[-1].strip() == "</svg>", "kernel of %s does not end with </svg>" % base
    lines = [ln for ln in lines[:-1] if not ln.startswith("<!--")]               # what is between the root tags
    k = 72.27 / 72.0                                            # bp -> CSS pt
    page, r = pymupdf.Rect(frag["page"]), pymupdf.Rect(frag["rect"])
    head = header(ch, base, work_root)
    head[0] = ("<!-- 图 %s/%s 的 SVG 重绘。画布 = 矢量片段 figures/%s/%s.pdf 的页面 (%.2f x %.2f bp), 坐标单位 bp, "
               "viewBox 0 0 %.2f %.2f, 1 px = %.5f pt (TeX pt); 片段里可见的只有一张内嵌位图 (%d x %d px, 放在 "
               "(%.2f, %.2f)-(%.2f, %.2f) bp), 位图部分在嵌套 <svg> 里按源像素坐标绘制。-->" % (
                   ch, base, ch, base, page.width, page.height, page.width, page.height, k, frag["W"], frag["H"],
                   r.x0, r.y0, r.x1, r.y1))
    # a CSS pt is a PostScript point: the page in bp is the width in pt, so one user unit is one bp
    return "\n".join(['<?xml version="1.0" encoding="UTF-8"?>'] + head + [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%.3fpt" height="%.3fpt" viewBox="0 0 %.2f %.2f">' % (
            page.width, page.height, page.width, page.height),
        '  <svg x="%.3f" y="%.3f" width="%.3f" height="%.3f" viewBox="0 0 %d %d">' % (
            r.x0, r.y0, r.width, r.height, frag["W"], frag["H"]),
    ] + ["    " + ln for ln in lines] + ["  </svg>", "</svg>"]) + "\n"


def fragment_check(pdf_old, pdf_new):
    """the printed fragment against the clipped fragment it replaces, both at 6x: the ink IoU (within a sixth of a
    bp) at the best shift of up to a bp, and that shift (dx, dy in bp).  The shapes should coincide; the text is
    set in substitute fonts, so the IoU need not be high, but the shift must be small."""
    def ink(path):
        d = pymupdf.open(path)
        pm = d[0].get_pixmap(matrix=pymupdf.Matrix(6, 6), colorspace=pymupdf.csGRAY)
        d.close()
        return np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width) < 128
    A, B = ink(pdf_old), ink(pdf_new)
    h, w = min(A.shape[0], B.shape[0]), min(A.shape[1], B.shape[1])
    A, B = A[:h, :w], B[:h, :w]
    ker = np.ones((3, 3), np.uint8)
    Ad = cv2.dilate(A.astype(np.uint8), ker).astype(bool)
    Bd = cv2.dilate(B.astype(np.uint8), ker).astype(bool)
    best = (0.0, 0, 0)
    for dy in range(-6, 7):
        for dx in range(-6, 7):
            a_ = Ad[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)]
            b_ = Bd[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
            u_ = A[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] | B[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
            iou = ((a_ & B[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]) | (b_ & A[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)])).sum() / max(1, u_.sum())
            if iou > best[0]:
                best = (float(iou), dx / 6.0, dy / 6.0)
    return best


# ------------------------------------------------------------------ install
def header(ch, base, work_root=WORK):
    """the comment lines written above <svg> of an installed figure (read by make_compare.py, tikz_check.py)"""
    d = os.path.join(work_root, base)
    rep = json.load(open(os.path.join(d, base + "_rep.json")))
    nodes = json.load(open(os.path.join(d, base + "_nodes.json")))
    outl = set(rep.get("outlined") or [])            # type whose reading could not be settled: traced, not set as text
    ol = []
    try:
        ol = json.load(open(os.path.join(d, base + "_labels.json")))
        outl |= {i for i, L in enumerate(ol) if L.get("outline")}
    except Exception:
        pass
    kept = [r for i, r in enumerate(rep["labels"]) if i not in outl]
    li = [r["iou"] for r in kept]
    fams = sorted({font_stack(n)[0] for n in nodes if n.get("text") and n.get("i") not in outl}) or ["-"]
    unit = float(re.search(r"1 px = ([0-9.]+) pt", open(os.path.join(d, base + ".svg"), encoding="utf-8").read()).group(1))
    head = [
        "<!-- 图 %s/%s 的 SVG 重绘。坐标 = 源位图像素 (x 向右, y 向下), viewBox 0 0 W H, 1 px = %.5f pt (TeX pt); 画布宽高 = 自然尺寸。-->" % (ch, base, unit),
        "<!-- 与源位图逐像素核对: 图形墨迹 IoU %.3f; 文字 %d 处, 最小 IoU %.2f; 字体 %s。-->" % (
            rep["ink"]["iou"], len(li), (min(li) if li else 1.0), ", ".join(fams)),
    ]
    script = {i for i, L in enumerate(ol) if L.get("script")}       # mathematics with subscripts, set down by hand
    ev = [r for i, r in enumerate(rep["labels"]) if i not in outl and i not in script and r.get("how") and r.get("how") != "pixel"]
    if ev:
        head.append("<!-- 其中 %d 处文字的字形与替代字体不够像 (IoU < 0.80), 以文字证据通过: 源位图与渲染图在同一位置读出同样的字, "
                    "且拼写属于文档词汇或与字形逐一吻合。-->" % len(ev))
    n_script = sum(1 for i in script if i not in outl)
    if n_script:
        head.append("<!-- 其中 %d 处文字是带下标的数学符号 (主字母斜体, 下标小号偏下), 由人工按字形与章节记号逐项排入: "
                    "读法不是 OCR 的结果, 位置是各自字形的墨迹中心。-->" % n_script)
    if rep.get("soft"):
        head.append("<!-- 图形未按笔画分解: 每个颜色层按暗度分成嵌套的色阶带, 逐带精确描摹(与源位图的墨迹逐像素一致, 缩放不失真)。-->")
    n_orph = sum(1 for i in outl if 0 <= i < len(ol) and ol[i].get("orphan"))
    if outl:
        head.append("<!-- 其中 %d 处文字的读法无法核实(原图文字过小或斜排): 按源位图逐笔描成矢量轮廓, 不出文字%s。-->" % (
            len(outl) - n_orph, "(另有 %d 组不属任何标签的字形同样描出)" % n_orph if n_orph else ""))
    # the acceptance record: strict, or the relaxed tier (shape and every reading verified; hairlines of another weight)
    try:
        import types
        labels = json.load(open(os.path.join(d, base + "_labels.json")))
        for L in labels:
            L.setdefault("tight", [0, 0, 1, 1])
        cen = None
        if os.path.exists(os.path.join(d, base + "_cen.json")):
            cen = np.array(json.load(open(os.path.join(d, base + "_cen.json"))), np.float32)
        ns = types.SimpleNamespace(labels=labels, cen=cen)
        ns.soft = bool(rep.get("soft", False))        # traced band by band: no fill criterion
        strict = T.verdict(ns, rep)
        if strict:
            head.append("<!-- 验收: 严格判据通过 (图形墨迹 IoU >= %.2f, 颜色、填充、每处文字的读法与位置均核对)。-->" % T.INK_IOU)
        elif T.verdict(ns, rep, relax=True):
            head.append("<!-- 验收: 放宽层 — 图形墨迹 IoU >= %.3f, 每处文字的读法均已核对; 与原图的差别只在细线的深浅/字重: %s。-->" % (
                T.RELAX_INK_IOU, "; ".join(rep.get("relaxed") or [])))
    except Exception as e:                                   # the record is incomplete: say so rather than stay silent
        head.append("<!-- 验收: 记录不完整 (%s)。-->" % e)
    return head


def svg_wellformed(text, what):
    """the SVG text must parse as XML with one <svg> root; returns the number of <text> elements"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise SystemExit("SVG of %s is not well-formed XML: %s" % (what, e))
    if not root.tag.endswith("svg"):
        raise SystemExit("SVG of %s has no <svg> root" % what)
    return sum(1 for _ in root.iter() if _.tag.endswith("text"))


def check_pdf_page(pdf, text):
    """the printed page of an SVG: MediaBox == CropBox == the figure's size, anchored at the origin, and the
    printed text layer carries every <text> element of the SVG (Chrome drops nothing on the way)"""
    import xml.etree.ElementTree as ET
    d = pymupdf.open(pdf)
    page = d[0]
    w = float(re.search(r'width="([0-9.]+)pt"', text).group(1))
    h = float(re.search(r'height="([0-9.]+)pt"', text).group(1))
    box = d.xref_get_key(page.xref, "MediaBox")[1]
    m = re.match(r"\[0 0 ([0-9.]+) ([0-9.]+)\]$", box)
    if not m or abs(float(m.group(1)) - w) > 0.06 or abs(float(m.group(2)) - h) > 0.06:
        raise SystemExit("%s: media box %s is not [0 0 %.3f %.3f]" % (pdf, box, w, h))
    printed = "".join(page.get_text().split())
    root = ET.fromstring(text)
    missing = [t.text for t in root.iter() if t.tag.endswith("text") and "".join((t.text or "").split()) not in printed]
    d.close()
    if missing:
        raise SystemExit("%s: text missing from the printed page: %s" % (pdf, missing[:5]))
    return True


def install(repo, ch, base, work_root=WORK):
    """verified figure -> figures/svg/<ch>/<base>.svg (with header) and figures/svgpdf/<ch>/<base>.pdf;
    a TikZ version of the same figure is removed.  A figure redrawn from a clipped fragment (a
    <name>_frag.json in the work record) becomes a fragment-sized SVG whose bitmap part is the redraw."""
    d = os.path.join(work_root, base)
    svg = os.path.join(d, base + ".svg")
    if not os.path.exists(svg):
        print("no work file for %s/%s" % (ch, base))
        return False
    os.makedirs(os.path.join(repo, "figures", "svg", ch), exist_ok=True)
    os.makedirs(os.path.join(repo, "figures", "svgpdf", ch), exist_ok=True)
    frag = None
    if os.path.exists(os.path.join(d, base + "_frag.json")):
        frag = json.load(open(os.path.join(d, base + "_frag.json")))
        text = fragment_svg(ch, base, work_root, frag)
    else:
        head = header(ch, base, work_root)
        body = [ln for ln in open(svg, encoding="utf-8").read().split("\n") if not ln.startswith("<!--")]   # the work file's own comment goes
        text = body[0] + "\n" + "\n".join(head) + "\n" + "\n".join(body[1:]) + "\n"
    svg_wellformed(text, "%s/%s" % (ch, base))           # a file browsers refuse to open is not installed
    dst = os.path.join(repo, "figures", "svg", ch, base + ".svg")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(text)
    out = os.path.join(repo, "figures", "svgpdf", ch, base + ".pdf")
    make_pdf(dst, out)
    check_pdf_page(out, text)
    if frag:
        # the clipped fragment the SVG replaces is no longer included: the converter takes figures/svgpdf/... instead
        old = os.path.join(repo, "figures", ch, base + ".pdf")
        if os.path.exists(old):
            iou, dx, dy = fragment_check(old, out)
            print("fragment check: ink IoU %.3f at 6x (best shift dx %.2f dy %.2f bp)" % (iou, dx, dy))
            if max(abs(dx), abs(dy)) > 0.5:
                raise SystemExit("the printed fragment is off the one it replaces by (%.2f, %.2f) bp" % (dx, dy))
            os.remove(old)
            print("removed figures/%s/%s.pdf" % (ch, base))
    old = os.path.join(repo, "figures", "tikz", ch, base + ".tex")
    if os.path.exists(old):
        os.remove(old)
        print("removed figures/tikz/%s/%s.tex" % (ch, base))
    print("installed figures/svg/%s/%s.svg + figures/svgpdf/%s/%s.pdf" % (ch, base, ch, base))
    return True


def _quiet(path, fig, rep, ok, t0):
    li = [r["iou"] for r in rep["labels"]]
    note = "" if ok else " (%d check)" % len(rep["bad"])
    result = "OK" if ok else "REVIEW"
    if not ok and T.verdict(fig, rep, relax=True):         # the relaxed tier: shape and readings verified, hairlines differ in weight
        result = "RELAXED"
        note += "  [relaxed: %s]" % "; ".join(rep.get("relaxed") or [])
    print("%-22s %5dx%-5d u=%.4f inkIoU=%.3f labels=%d minIoU=%.2f%s RESULT=%s  %.0fs" % (
        os.path.basename(path), fig.W, fig.H, fig.unit, rep["ink"]["iou"], len(li), min(li) if li else 1.0,
        note, result, time.time() - t0), flush=True)


if __name__ == "__main__":
    args = sys.argv[1:]
    quiet = "-q" in args
    args = [a for a in args if a != "-q"]
    if args and args[0] == "--install":
        n = 0
        for nm in args[2:]:
            if nm.strip():
                ch, base = nm.strip().split("/")
                n += install(args[1], ch, base)
        print("INSTALLED", n)
    elif args and args[0] == "--pdf":
        for s in args[1:]:
            d, fn = os.path.split(s)
            # figures/svg/<ch>/x.svg -> figures/svgpdf/<ch>/x.pdf (what the document includes)
            out = (os.path.join(os.path.dirname(os.path.dirname(d)), "svgpdf", os.path.basename(d), fn[:-4] + ".pdf")
                   if os.path.basename(d) != "svgpdf" and fn.endswith(".svg")
                   and os.path.basename(os.path.dirname(d)) == "svg" else None)
            print(make_pdf(s, out))
    elif args and args[0] == "--fragment":
        # clipped fragments (figures/<ch>/<name>.pdf) that are bitmaps: redraw the bitmap, compose the fragment-sized SVG
        for nm in args[2:]:
            if not nm.strip():
                continue
            ch, base = nm.strip().split("/")
            t0 = time.time()
            try:
                fig, nodes, rep, ok = process_fragment(os.path.join(args[1], "figures", ch, base + ".pdf"), verbose=not quiet)
                if quiet:
                    _quiet(base, fig, rep, ok, t0)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print("%-22s FAILED: %s" % (base, e), flush=True)
    elif args and args[0] == "--from-tikz":
        for nm in args[2:]:
            if not nm.strip():
                continue
            ch, base = nm.strip().split("/")
            t0 = time.time()
            try:
                fig, nodes, rep, ok = process_tikz(os.path.join(args[1], "figures", "tikz", ch, base + ".tex"), source_png(ch, base, args[1]),
                                                   verbose=not quiet)
                if quiet:
                    _quiet(base, fig, rep, ok, t0)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print("%-22s FAILED: %s" % (base, e), flush=True)
    else:
        for path in args:
            t0 = time.time()
            try:
                fig, nodes, rep, ok = process(path, verbose=not quiet)
                if quiet:
                    _quiet(path, fig, rep, ok, t0)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print("%-22s FAILED: %s" % (os.path.basename(path), e), flush=True)
