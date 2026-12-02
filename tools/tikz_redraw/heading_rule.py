#!/usr/bin/env python
"""Redraw the chapter-heading ornament as TikZ (tools/tikz_redraw/heading_rule.py).

    python heading_rule.py <heading_rule.png> <out.tex>

The ornament is the rule under a chapter title: a red line with a small emblem
at its left end and a small square at its right end.  The source PDF carries it
as a 4016 x 138 px bitmap; the converter used to copy it to
figures/heading_rule.png and main.tex included it at \textwidth.  This script
traces that bitmap once and writes TikZ with the same box (\textwidth wide,
138 px high, baseline on the bottom edge), so the PNG is no longer needed:

  * every coordinate is a source pixel, y downwards;
  * 1 px = \\textwidth/4016 (the scale the bitmap was printed at);
  * the emblem is its traced silhouette, filled light pink left of the
    pink/red boundary and with the bitmap's horizontal red-to-white gradient
    (a function of x only) right of it;
  * the rule and the square are plain filled rectangles.

The colours are not written into the TeX: the script prints the \\definecolor
lines for the preamble of main.tex (ubhrred, ubhrpink, ubhrstart, ubhrmid,
ubhrend).  The result is committed as figures/tikz/heading_rule.tex.  The
bitmap can be recovered from the history of the repository:

    git show 191dcca:figures/heading_rule.png > /tmp/heading_rule.png
"""
import sys

import cv2
import numpy as np

W, H = 4016, 138               # size of the source bitmap, px
EMBLEM_X = 231                 # the emblem ends here; the rule starts here
INK = 236                      # a pixel darker than this in any channel is ink
RED_G = 60                     # red of the gradient: green below this
GRAD_X = (96, 136, 229)        # the gradient: red at 96, one change of slope, white at the edge
RULE = (231, 66, 3985, 72)     # x0, y0, x1, y1 of the rule
SQUARE = (3981, 52, 4015.25, 86.5)


def ink_mask(rgb):
    sub = rgb[:, :EMBLEM_X]
    mask = (sub.min(axis=2) < INK).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    return (lab == 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)


def silhouette(mask):
    """Outer contour of the emblem as a list of (x, y) pixel coordinates,
    moved half a pixel outwards: a polygon through the centres of the boundary
    pixels would make the emblem half a pixel smaller all round."""
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cnt = max(cnts, key=cv2.contourArea).astype(np.float32)
    poly = [tuple(float(v) for v in q[0]) for q in cv2.approxPolyDP(cnt, 0.6, True)]
    pts = np.array(poly)
    centre = pts.mean(axis=0)
    n = len(pts)
    out = []
    for i in range(n):
        e0 = pts[i] - pts[i - 1]
        e1 = pts[(i + 1) % n] - pts[i]
        n0 = np.array([e0[1], -e0[0]])
        n1 = np.array([e1[1], -e1[0]])
        n0 /= np.linalg.norm(n0) + 1e-9
        n1 /= np.linalg.norm(n1) + 1e-9
        if np.dot(n0, pts[i] - centre) < 0:
            n0, n1 = -n0, -n1
        bis = n0 + n1
        bis /= np.linalg.norm(bis) + 1e-9
        out.append(tuple(pts[i] + 0.5 / max(0.7, float(np.dot(bis, n0))) * bis))
    return [(round(float(x), 1), round(float(y), 1)) for x, y in out]


def boundary(rgb, ink):
    """The pink/red boundary of the emblem: one x per row, top to bottom.

    Between the two notches it is where the light pink ends and the red begins,
    to a tenth of a pixel: the pixel in which the colour changes counts for the
    share of it that is red.  Inside the notches it is the right edge of the
    white wedge, where the wedge ends and the right horn begins.
    """
    g = rgb[..., 1]
    out = []
    for y in range(H):
        row = ink[y]
        x = 60
        while x < 229 and (row[x] or not (not row[x + 1] and not row[x + 2])):
            x += 1                    # the left wing, then the white wedge
        while x < 229 and not row[x]:
            x += 1
        if x < 229 and x > 100 and not (g[y, :x + 1] < RED_G).any():
            out.append((x - 0.5, y))  # inside a notch: the wedge's right edge
            continue
        j = int(np.argmax(g[y, :229] < 150))              # the first pixel that is not pink
        cover = min(1.0, max(0.0, (201.0 - g[y, j]) / 199.0))
        out.append((round(j + 1 - cover, 1), y))
    return out


def smooth(pts, tol=0.8):
    """Drop the points a polyline does not need (keeps it within tol px)."""
    cnt = np.array([[q] for q in pts], dtype=np.float32)
    ap = cv2.approxPolyDP(cnt, float(tol), False)
    return [(round(float(q[0][0]), 1), round(float(q[0][1]), 1)) for q in ap]


def median_rgb(rgb, x0, y0, x1, y1):
    return [int(v) for v in np.median(rgb[y0:y1, x0:x1].reshape(-1, 3), axis=0)]


def gradient(rgb):
    """The gradient's colours at GRAD_X = (a, b, e): two straight segments per
    channel, fitted to the median profile of the middle rows.  The bitmap's
    gradient is slightly concave (1.55 green levels per px from the red edge
    to b, 1.9 beyond), so one straight segment would be too light near the red.
    Returns, per channel, (value at a, segment 1 at b, segment 2 at b, value at e).
    """
    prof = np.median(rgb[50:88, 96:229], axis=0)          # x - 96 -> rgb
    xs = np.arange(96, 229)
    a, b, e = GRAD_X
    s1, s2 = (xs >= a) & (xs <= b), (xs >= b) & (xs <= e)
    out = []
    for c in range(3):
        k1, m1 = np.polyfit(xs[s1], prof[s1, c], 1)
        k2, m2 = np.polyfit(xs[s2], prof[s2, c], 1)
        out.append((k1 * a + m1, k1 * b + m1, k2 * b + m2, k2 * e + m2))
    return out


def tex(out, poly, curve):
    p = " -- ".join("(%g,%g)" % q for q in poly)
    c = " -- ".join("(%g,%g)" % q for q in curve)
    a, b, e = GRAD_X
    body = r"""% Chapter-heading ornament: the rule under a chapter title, with an emblem at its
% left end and a small square at its right end.
% Redrawn as vector graphics from the 4016 x 138 px bitmap the source PDF carries
% (tools/tikz_redraw/heading_rule.py).  Coordinates are source pixels, y downwards,
% 1 px = \textwidth/4016 -- the scale the bitmap was printed at -- so the picture
% is \textwidth wide and 138 px (16.6 pt) high with its baseline on the bottom edge.
% The emblem is its traced silhouette: light pink left of the pink/red boundary,
% a horizontal red-to-white gradient (a function of x only, as in the bitmap) right of it.
% The colours (ubhr...) are defined in main.tex.
\pgfmathsetlengthmacro{\hrunit}{\textwidth/4016}%
\begin{tikzpicture}[x=\hrunit, y=-\hrunit]
\useasboundingbox (0,0) rectangle (4016,138);
\begin{scope}
  \clip __POLY__ -- cycle;
  \fill[ubhrpink] (0,0) rectangle (229,138);
  \begin{scope}
    \clip __CURVE__ -- (260,137) -- (260,0) -- cycle;
    \fill[ubhrstart] (90,0) rectangle (__A__,138);
    \shade[left color=ubhrstart, right color=ubhrmid, shading=axis] (__A__,0) rectangle (__B__,138);
    \shade[left color=ubhrmid, right color=ubhrend, shading=axis] (__B__,0) rectangle (__E__,138);
  \end{scope}
\end{scope}
\fill[ubhrred] (231,66) rectangle (3985,72);
\fill[ubhrred] (3981,52) rectangle (4015.25,86.5);
\end{tikzpicture}%"""
    body = (body.replace("__POLY__", p).replace("__CURVE__", c)
                .replace("__A__", str(a)).replace("__B__", str(b)).replace("__E__", str(e)))
    with open(out, "w", encoding="utf-8") as f:
        f.write(body + "\n")


def main(argv):
    if len(argv) != 3:
        sys.exit(__doc__)
    bgr = cv2.imread(argv[1], cv2.IMREAD_UNCHANGED)
    rgb = bgr[:, :, ::-1].astype(float)
    if rgb.shape[:2] != (H, W):
        sys.exit("expected a %dx%d bitmap, got %dx%d" % (W, H, *rgb.shape[:2]))
    ink = ink_mask(rgb)
    poly = silhouette(ink)
    curve = smooth(boundary(rgb, ink.astype(bool)))
    tex(argv[2], poly, curve)
    print("heading rule: emblem %d vertices, boundary %d points -> %s" % (len(poly), len(curve), argv[2]))
    cols = [("ubhrpink", median_rgb(rgb, 5, 40, 85, 98)), ("ubhrred", median_rgb(rgb, 300, 67, 3900, 71)),
            ("ubhrred (square)", median_rgb(rgb, 3984, 56, 4012, 82))]
    seg = gradient(rgb)
    a, b, e = GRAD_X
    cols += [("ubhrstart", [int(round(c[0])) for c in seg]),
             ("ubhrmid", [int(round((c[1] + c[2]) / 2)) for c in seg]),
             ("ubhrend", [int(round(c[3])) for c in seg])]
    for name, col in cols:
        print("%% \\definecolor{%s}{HTML}{%02X%02X%02X}    %% RGB(%d,%d,%d)" % ((name, *col, *col)))


if __name__ == "__main__":
    main(sys.argv)
