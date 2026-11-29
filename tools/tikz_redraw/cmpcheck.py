"""cmpcheck.py <compare.pdf> : numeric layout check of the "original bitmap vs TikZ" pages made by make_compare.py.

Every figure page has two rows, each with the original bitmap on the left and the TikZ version on the right:
the "same size" row (the whole figure) and the "zoom 3x" row (a window around the longest text label).  The check
measures, per row, where the ink of the two halves lies and how much there is: a row with (almost) no ink on one
side, or with very different amounts on the two sides, is a layout problem or a bad redraw.  Ink amounts differ
a little even for a good redraw (anti-aliasing of thin lines, a different font), so only gross mismatches count."""
import sys

import numpy as np
import pymupdf

d = pymupdf.open(sys.argv[1])
Z = 3.0                                  # render zoom (px per pt)
bad = 0
print("page | row | original: y range, ink px | TikZ: y range, ink px | TikZ/original ink")


def half_info(ink, y0, y1, cols):
    sub = ink[int(y0 * Z):int(y1 * Z), cols]
    rows = np.where(sub.any(axis=1))[0]
    if not len(rows):
        return None
    return ((rows.min() + int(y0 * Z)) / Z, (rows.max() + int(y0 * Z)) / Z, int(sub.sum()))


for pno in range(1, len(d)):
    p = d[pno]
    pix = p.get_pixmap(matrix=pymupdf.Matrix(Z, Z), colorspace=pymupdf.csGRAY)
    ink = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width) < 200      # grey rules (0.63 = 161) count as ink
    mid = pix.width // 2
    # the "same size" row starts with the left image, placed at a fixed x; the zoom image is clipped by its picture
    # box, so its placement rectangle says nothing about where that row lies
    top = [pymupdf.Rect(i["bbox"]) for i in p.get_image_info()
           if 40 < i["bbox"][0] < 46 and 60 < i["bbox"][1] < 130 and i["bbox"][2] < 300]
    if len(top) != 1:
        print("p%-3d cannot find the 'same size' row (images: %s)" % (
            pno + 1, [tuple(round(c) for c in i["bbox"]) for i in p.get_image_info()]))
        bad += 1
        continue
    rows = [("same size", top[0].y0 - 2, top[0].y1 + 2), ("zoom 3x", top[0].y1 + 10, top[0].y1 + 205)]
    title = " / ".join(w[4] for w in p.get_text("words") if w[1] < 60)[:70]
    print("p%-3d %s" % (pno + 1, title))
    for name, y0, y1 in rows:
        L = half_info(ink, y0, y1, slice(0, mid))
        R = half_info(ink, y0, y1, slice(mid, None))
        ok = L is not None and R is not None and L[2] >= 500 and R[2] >= 500 and 0.5 <= R[2] / L[2] <= 2.0
        bad += not ok
        print("     %-10s y %4.0f-%4.0f ink %7d | y %4.0f-%4.0f ink %7d | %.2f%s" % (
            name, L[0] if L else 0, L[1] if L else 0, L[2] if L else 0,
            R[0] if R else 0, R[1] if R else 0, R[2] if R else 0,
            (R[2] / L[2]) if L and R else 0.0, "" if ok else "   <-- CHECK"))
    out = [w[4] for w in p.get_text("words") if w[2] > 578 or (w[3] > 806 and w[1] < 815)]
    if out:
        print("     words out of place: %s" % out[:5])
        bad += 1
print("CMP_CHECK pages=%d %s" % (len(d), "OK" if bad == 0 else "BAD %d" % bad))
